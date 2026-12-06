import logging
from django.conf import settings
from rest_framework import serializers
from .models import *
from django.db import IntegrityError
from django.db.models import Max
from django.db import transaction
from django.db.models import F
from utils.pii_guard import process_secure_image_attachment_pipeline, process_secure_pending_text_pipeline
from utils.crypto import decrypt_cryptojs_aes
from datetime import datetime, timedelta
from django.utils import timezone
from django.core import signing
import time
from django.core.exceptions import PermissionDenied
from .tasks import async_create_attachment_task
import secrets
from django.core.cache import cache

log = logging.getLogger(__name__)

# ========================== Validate process =========================
CAN_VIEW_ROLE = {'Admin', 'Pharmacist', 'Manager', 'Dispenser'}
PATIENT_MANAGE_ROLE = {
    Staff.Role.ADMIN,
    Staff.Role.PHARMACIST,
    Staff.Role.MANAGER,
    Staff.Role.DISPENSER,
}
CAN_CHECK_SCRIPT = {
    Staff.Role.ADMIN,
    Staff.Role.PHARMACIST
}
PHARMACIST_ONLY_STATUS = {
    PatientBatch.Status.REJECTED,
    PatientBatch.Status.READY_FOR_DOCUMENTS
}
CAN_UPLOAD_BASE64_IMG = {
    Staff.Role.ADMIN,
    Staff.Role.MANAGER,
    Staff.Role.PHARMACIST,
    Staff.Role.DISPENSER
}

def valid_manage_staff_request(request, validated_data=None):
    log.debug("valid_manage_staff_request begin")
    is_superuser = request.user.is_superuser
    pharmacy_id = validated_data.get('pharmacy_id')

    if is_superuser and pharmacy_id:
        log.debug(f"superuser: {request.user} try to create staff")
        pharmacy = Pharmacy.objects.filter(id=pharmacy_id).first()
        if not pharmacy:
            log.error("Selected pharmacy not existed")
            raise serializers.ValidationError({"Pharmacy License": "Unauthorized"})
        return pharmacy, None
    else:
        pharmacy = request.pharmacy
        user = request.staff

        if not user:
            log.error("Staff token is missing or invalid.")
            raise PermissionDenied("Unauthorized: Staff token is missing or invalid.")

        if not pharmacy.has_authorized:
            log.error("Pharmacy license unauthorized")
            raise serializers.ValidationError({"Pharmacy License": "Unauthorized"})

        if not (user and (user.is_admin or user.is_manager)):
            log.error("requested_user unauthorized")
            raise serializers.ValidationError({"requested_user": "Unauthorized"})
    
    log.debug("valid_manage_staff_request end")
    return pharmacy, user
    
def valid_manage_request(request):
    pharmacy = getattr(request, 'pharmacy', None)
    user = getattr(request, 'staff', None)

    if pharmacy is None:
        raise PermissionDenied("Unauthorized: pharmacy authentication is missing.")

    # superuser 保留舊行為，但不可再讓 None.is_staff 炸 500
    if user is None and not pharmacy.is_staff:
        raise PermissionDenied("Unauthorized: Staff token is missing or invalid.")

    if not pharmacy.has_authorized and not pharmacy.is_staff:
        raise serializers.ValidationError({"Pharmacy License": "Unauthorized"})

    if user is not None and not pharmacy.is_staff and user.role not in PATIENT_MANAGE_ROLE:
        raise serializers.ValidationError({"requested_user": "Unauthorized"})

    return pharmacy, user

def valid_manage_patient_request(request, validated_data=None, instance=None):
    log.debug("valid_manage_patient_request begin")
    pharmacy, user = valid_manage_request(request)

    valid_payment_status = [PatientBatch.PaymentStatus.UNPAID, PatientBatch.PaymentStatus.PAID]

    new_payment_status = None
    curr_payment_status = None

    if validated_data:
        new_payment_status = validated_data.get('payment_status')
    if instance:
        # instance 可能是 Patient（沒有 payment_status）或 PatientBatch，Patient 時視為 None
        curr_payment_status = getattr(instance, 'payment_status', None)

    controlled_fields = [
        'patient', 'week_supply', 'notes', 'cycle_week', 'start_date', 'status', 
        'after_reject_status', 'rejection_reason', 'is_account_payment', 'has_invoice', 
        'has_reminder', 'last_modified_by', 'checked_by', 'checked_at', 'collected_at', 
        'paid_at', 'updated_at', 'created_at'
    ]

    if curr_payment_status and new_payment_status:
        if user.role not in PATIENT_MANAGE_ROLE and any(field in controlled_fields for field in validated_data.keys()):
            raise serializers.ValidationError({"requested_user": "Unauthorized"})
        if curr_payment_status and new_payment_status in valid_payment_status:
            return pharmacy, user
    
    log.debug("valid_manage_patient_request end")
    return pharmacy, user

def valid_manage_request(request):
    pharmacy = getattr(request, 'pharmacy', None)
    user = getattr(request, 'staff', None)

    if pharmacy is None:
        raise PermissionDenied("Unauthorized: pharmacy authentication is missing.")

    # superuser 保留舊行為，但不可再讓 None.is_staff 炸 500
    if user is None and not pharmacy.is_staff:
        raise PermissionDenied("Unauthorized: Staff token is missing or invalid.")

    if not pharmacy.has_authorized and not pharmacy.is_staff:
        raise serializers.ValidationError({"Pharmacy License": "Unauthorized"})

    if user is not None and not pharmacy.is_staff and user.role not in PATIENT_MANAGE_ROLE:
        raise serializers.ValidationError({"requested_user": "Unauthorized"})

    return pharmacy, user

def valid_upload_request(request, validated_data=None):
    pharmacy, staff = valid_manage_request(request)

    if staff is None:
        raise PermissionDenied("Unauthorized: a staff token is required to upload.")

    has_base64 = bool(validated_data.get('image_base64'))
    if not has_base64:
        raise serializers.ValidationError(
            {"image_base64": "'image_base64' must be provided."}
        )

    if staff.role not in CAN_UPLOAD_BASE64_IMG:
        log.warning(f"Staff {staff.id} ({staff.role}) unauthorized for base64 upload")
        raise serializers.ValidationError(
            {"image_base64": "Your role is not authorized to upload encrypted attachments."}
        )

    batch = validated_data.get('batch')
    if batch is None or batch.patient.pharmacy_id != pharmacy.id:
        raise PermissionDenied("Unauthorized: batch does not belong to this pharmacy.")

    return (pharmacy, staff)

# ============== verify_upload_token ===============
UPLOAD_TOKEN_SALT = "websterpak.attach.upload"
UPLOAD_TOKEN_TTL = 300            # 5 分鐘
MAX_UPLOADS_PER_TOKEN = 10        # 同一條 QR 連結最多上傳張數
MAX_ATTACHMENTS_PER_BATCH = 30    # 單一 batch 附件上限
MAX_IMAGE_BASE64_CHARS = 8_000_000


def issue_upload_token(pharmacy, staff, batch):
    """只可由已通過 JWT + X-Staff-Token 的請求呼叫（views.upload_token）。"""
    if not pharmacy or not staff or not staff.is_active:
        raise PermissionDenied("Unauthorized: staff token is missing or invalid.")
    if staff.pharmacy_id != pharmacy.id:
        raise PermissionDenied("Unauthorized: staff does not belong to this pharmacy.")
    if staff.role not in CAN_UPLOAD_BASE64_IMG:
        raise PermissionDenied("Your role is not authorized to upload attachments.")
    if batch.patient.pharmacy_id != pharmacy.id:
        raise PermissionDenied("Unauthorized: batch does not belong to this pharmacy.")

    now = int(time.time())
    token = signing.dumps(
        {
            "b": batch.id,                  # 綁 batch
            "p": pharmacy.id,               # 綁藥局
            "s": staff.id,                  # 綁簽發者 → 公開上傳時反查Staff
            "exp": now + UPLOAD_TOKEN_TTL,
            "jti": secrets.token_urlsafe(16),
        },
        salt=UPLOAD_TOKEN_SALT,
    )
    return {"token": token, "expires_in": UPLOAD_TOKEN_TTL}


def verify_upload_token(token, batch_id):
    """公開上傳唯一的信任來源：簽章驗證 + DB 反查出來的 Staff。"""
    if not token:
        raise PermissionDenied("Missing upload token.")

    try:
        payload = signing.loads(
            str(token), salt=UPLOAD_TOKEN_SALT, max_age=UPLOAD_TOKEN_TTL
        )
    except Exception:
        # BadSignature / SignatureExpired / 格式錯誤一律 403，不揭露細節
        raise PermissionDenied("Invalid or expired upload token.")

    # token 只能用在它被簽發的那個 batch
    if str(payload.get("b")) != str(batch_id):
        raise PermissionDenied("Upload token does not match this batch.")

    pharmacy = Pharmacy.objects.filter(id=payload.get("p")).first()
    if pharmacy is None:
        raise PermissionDenied("Upload token is no longer valid.")

    staff = Staff.objects.filter(
        id=payload.get("s"),
        pharmacy=pharmacy,
        is_active=True,
    ).first()
    if staff is None:
        raise PermissionDenied("The staff that issued this link is inactive.")
    if staff.role not in CAN_UPLOAD_BASE64_IMG:
        raise PermissionDenied("This staff role is not allowed to upload attachments.")

    batch = (
        PatientBatch.objects
        .filter(id=batch_id, patient__pharmacy=pharmacy)
        .select_related('patient')
        .first()
    )
    if batch is None:
        raise PermissionDenied("Upload token does not match this batch.")

    # 手機可以連拍，所以不做「一次性」，改用張數上限
    jti = payload.get("jti")
    if not jti:
        raise PermissionDenied("Invalid upload token.")

    key = f"attach_upload_count:{jti}"
    if cache.add(key, 1, timeout=UPLOAD_TOKEN_TTL + 60):
        used = 1
    else:
        try:
            used = cache.incr(key)
        except ValueError:
            used = MAX_UPLOADS_PER_TOKEN + 1
    if used > MAX_UPLOADS_PER_TOKEN:
        raise PermissionDenied("This upload link has reached its upload limit.")

    if BatchAttachment.objects.filter(batch=batch).count() >= MAX_ATTACHMENTS_PER_BATCH:
        raise PermissionDenied("This batch already has the maximum number of attachments.")

    return batch, pharmacy, staff
# ============== verify_upload_token ===============
    
# ========================== Validate process =========================

# ========================== Staff_code login =========================

def authenticate_staff_generate_token(pharmacy, staff_code: str, pin: str) -> Staff:
    """
    Authenticate staff using pharmacy context, staff code, and PIN.
    Raises ValidationError if authentication fails.
    """
    if not pharmacy:
        raise serializers.ValidationError("Pharmacy authentication context is missing.")

    if not staff_code or not pin:
        raise serializers.ValidationError("Both staff code and PIN are required.")

    try:
        staff = Staff.objects.get(pharmacy=pharmacy, staff_code__iexact=staff_code.strip(), is_active=True)
    except Staff.DoesNotExist:
        raise serializers.ValidationError("Staff member not found or inactive.")

    if not staff.check_pin(pin):
        raise serializers.ValidationError("Invalid security PIN.")
    
    # token will expire within 24 hrs
    expire_timestamp = time.time() + 86400

    payload = {
                "staff_id": staff.id,
                "pharmacy_id": pharmacy.id,
                "exp": expire_timestamp
            }
    
    staff_token = signing.dumps(payload)

    return staff, staff_token

# ========================== Staff_code login =========================

# ========================== Create Pharmacy =========================
def create_pharmacy(validated_data, request):
    if not request.user.is_staff:
        log.error(f"P{request.user} attempted to create a pharmacy without staff permission")
        raise serializers.ValidationError({"authorization_error": "Unauthorized"})
    
    try:
        password = validated_data.pop('password', None)
        new_pharmacy = Pharmacy(**validated_data)
        
        if password:
            new_pharmacy.set_password(password)
        new_pharmacy.save()

        return new_pharmacy

    except IntegrityError as e:
        log.error(f"Failed to create pharmacy due to integrity error: {str(e)}")
        raise serializers.ValidationError({"detail": "Database integrity error or duplicate field value."})

    except Exception as e:
        log.exception(f"Unexpected error during create a pharmacy: {str(e)}")
        raise e

# ========================== Update Pharmacy =========================
def update_pharmacy(instance, validated_data, request):
    if not request.user.is_staff:
        log.error(f"User {request.user} attempted to update pharmacy without staff permission")
        raise serializers.ValidationError({"authorization_error": "Unauthorized"})
    
    new_password = validated_data.pop('password', None)

    try:
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if new_password:
            instance.set_password(new_password)

        instance.save()
        return instance

    except IntegrityError as e:
        # 精準捕捉資料庫限制錯誤（例如：Email 重複或 UNIQUE 規範衝突）
        log.error(f"Pharmacy update failed due to integrity error: {str(e)}")
        raise serializers.ValidationError({"detail": "Database integrity error or duplicate field value."})

    except Exception as e:
        # 捕捉未預期的例外，記錄 Log 後重新拋出，絕不 silently pass！
        log.exception(f"Unexpected error during pharmacy update: {str(e)}")
        raise e

# ========================== Create Staff =========================
def create_staff(validated_data, request):
    log.info(f"create_staff process begin")
    pharmacy, _ = valid_manage_staff_request(request, validated_data)

    validated_data['pharmacy'] = pharmacy
    pin_code = validated_data.pop('pin_code', None)

    admin_role = Staff.Role.ADMIN
    role = validated_data.get('role')
    superuser = request.user.is_superuser
    staff_role = getattr(request, 'staff', None) and request.staff.role == admin_role
    if role == admin_role and not (superuser or staff_role):
        raise serializers.ValidationError({"requested_user": "Unauthorized"})
    
    if Staff.objects.filter(pharmacy=pharmacy, staff_code=validated_data.get('staff_code', None)).exists():
        raise serializers.ValidationError({"staff_code": "Staff code already exists"})

    try:
        if Staff(role=validated_data.get('role', None)).get_role_display() in CAN_VIEW_ROLE:
            validated_data['can_view_all'] = True

        new_staff = Staff(**validated_data)
        if pin_code:
            new_staff.set_pin(pin_code)
            
        new_staff.save()
        log.info(f"create_staff succeed - staff: {new_staff.staff_code}")
        return new_staff

    except IntegrityError as e:
        # 🌟 2. 捕捉資料庫層級的唯一性限制錯誤，轉成 DRF 的 ValidationError (HTTP 400)
        log.warning(f"Integrity error in create_staff: {e}")
        raise serializers.ValidationError({"staff_code": "Staff code already exists"})
        
    except serializers.ValidationError:
        raise
        
    except Exception as e:
        log.error(f"create_staff failed: {e}", exc_info=True)
        # 這裡的 raise 會導致 500 錯誤，因此未預期的 exception 才會進到這裡
        raise

# ========================== Update Staff =========================
def validate_staff_update(instance, request, validated_data):
    _, staff = valid_manage_staff_request(request)
    log.debug(f"validate_deactivation start - instance: {instance}, staff: {staff}")
    if not staff:
        raise serializers.ValidationError({"staff": "Unauthorized"})

    if validated_data.get('is_active', True) is False:
        if instance.is_admin:
            log.error(f"{staff} is attempted to deactivate admin accounts")
            raise serializers.ValidationError({"is_active": "Cannot deactivate admin accounts"})

        if instance == staff:
            log.error(f"{staff} - Cannot deactivate yourself")
            raise serializers.ValidationError({"is_active": "Cannot deactivate yourself"})

    log.debug("validate_deactivation finished")

    log.debug(f"validate_role_update start - instance: {instance}, staff: {staff}")
    new_role = validated_data.get('role', None)

    if new_role is not None:
        if instance.is_admin:
            log.error("Cannot update admin role")
            raise serializers.ValidationError({"role": "Cannot update admin role"})

        if instance == staff and not staff.is_admin:
            log.error("Managers cannot change their own role")
            raise serializers.ValidationError({"role": "Managers cannot change their own role"})

        # 安全地驗證 role 是否在合法 Choices 中，防止無效 input 導致 Crash
        valid_roles = [choice[0] for choice in Staff.Role.choices]
        if new_role not in valid_roles:
            log.error(f"Invalid role choice. Valid options are: {valid_roles}")
            raise serializers.ValidationError({"role": f"Invalid role choice. Valid options are: {valid_roles}"})

        # 安全更新 can_view_all 權限
        # 直接使用 dict 比對，免去建立物件實例的開銷與風險
        role_display_map = dict(Staff.Role.choices)
        role_display_name = role_display_map.get(new_role)

        validated_data['can_view_all'] = (role_display_name in CAN_VIEW_ROLE)

    log.debug("validate_role_update finished")

def update_staff(instance, validated_data, pin_code=None):    
    log.debug(f"update_staff start - instance: {instance.staff_code}")
    try:
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if pin_code:
            instance.set_pin(pin_code)
        instance.save()

        log.info(f"update_staff succeed - member updated: {instance.staff_code}")
        return instance

    except Exception as e:
        log.error(f"update_staff failed - instance: {instance.staff_code}: {e}", exc_info=True)
        raise

# ========================== Create Patient =========================
def create_patient(validated_data, request):
    log.info(f"create_patient process begin")
    log.debug("create_patient - validate request data/authorization")
    pharmacy, _ = valid_manage_patient_request(request)
    log.debug("create_patient - request has been validated")

    new_patient_code = validated_data.get('patient_code', None).upper()
    validated_data['patient_code'] = new_patient_code
    validated_data['pharmacy'] = pharmacy

    if Patient.objects.filter(pharmacy=pharmacy, patient_code=validated_data.get('patient_code', None)).exists():
        log.debug(f"{validated_data.get('patient_code', None)} - already existed")
        raise serializers.ValidationError({"patient_code": f"{validated_data.get('patient_code', None)} - already existed"})
    
    try:
        log.debug(f"creating new patient - {validated_data.get('patient_code', None)}")
        new_patient = Patient(**validated_data)
        new_patient.save()
        log.debug(f"{validated_data.get('patient_code', None)} - created")
        return new_patient
    except IntegrityError as e:
        log.warning(f"Integrity error in create_staff: {e}")
        raise serializers.ValidationError({"patient_code": "Patient code already exists"})
        
    except serializers.ValidationError:
        raise
        
    except Exception as e:
        log.error(f"create_patient failed: {e}", exc_info=True)
        raise

# ========================== Update Patient =========================
def update_patient(instance, validated_data, request):
    log.debug("update_patient - validate request data/authorization")
    valid_manage_patient_request(request, validated_data, instance)
    log.debug("update_patient - request has been validated")

    log.debug(f"update_patient start - instance: {instance.patient_code}")
    try:
        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        instance.save()

        log.info(f"update_patient succeed - member updated: {instance.patient_code}")
        return instance

    except Exception as e:
        log.error(f"update_patient failed - instance: {instance.patient_code}: {e}", exc_info=True)
        raise

# ========================== Create PatientBatch =========================
# ========================== validate =========================
def validate_attrs(request, attrs, instance=None):
    patient = attrs.get('patient')
    staff = request.staff
    pharmacy = request.pharmacy

    # 🌟 實作判斷邏輯：分開處理新增與更新
    if instance is None:
        # 1. 【新增模式】：patient_code 是必填的
        patient_code = attrs.pop('patient_code', None)
        if not patient_code and not attrs.get('patient'):
            raise serializers.ValidationError({"patient_code": "This field is required for creation."})
    else:
        # 2. 【更新模式】：patient_code 是選填的，沒傳就安全跳過
        patient_code = attrs.pop('patient_code', None)

    if not staff:
        raise serializers.ValidationError("Unauthorized: Staff context is missing.")

    if not pharmacy:
        raise serializers.ValidationError("Unauthorized: Pharmacy context is missing.")
    
    if not staff.pharmacy == pharmacy:
        raise serializers.ValidationError("Unauthorized: Invalid staff/pharmacy.")

    if not patient and patient_code:
        patient, created = Patient.objects.get_or_create(
            pharmacy=pharmacy,
            patient_code__iexact=patient_code.strip(),
            defaults={'patient_code': patient_code.strip().upper()}
        )
        # 3. 把解析出來的 Patient 實例塞回 attrs，騙過後續的驗證
        attrs['patient'] = patient

    return attrs
# ========================== validate =========================

def get_cycle_week_from_date(start_date):
    if start_date is None:
        return 1
        
    # Get the ISO week number of the year
    iso_week = start_date.isocalendar()[1]
    
    # Modulo 4 to cycle week numbers between 1, 2, 3, and 4
    cycle = ((iso_week - 1) % 4) + 1
    return cycle

def create_patient_batch(validated_data, request):
    log.info("create_patient_batch process begin")
    log.debug("create_patient_batch - validate request data/authorization")
    _, staff = valid_manage_request(request)
    log.debug("create_patient_batch - request has been validated")

    # Check for PII content in notes
    notes = validated_data.get('notes')
    if notes:
        try:
            check_result = process_secure_pending_text_pipeline(None, notes)

            if check_result is not True:
                reason = check_result.get("reason", "Detected sensitive or prohibited PII content.")
                log.warning(f"PII Check Failed for Staff {staff.id}: {reason}")

                raise serializers.ValidationError({
                    "note": f"Content failed security inspection: {reason}"
                })

        except serializers.ValidationError:
            raise

        except Exception as e:
            log.error(f"Attachment decryption failed for Staff {staff.id}: {str(e)}")
            raise serializers.ValidationError({"note": "Invalid or corrupted encrypted payload."})

    packs_data = validated_data.pop('packs', [])

    if PatientBatch.objects.filter(**validated_data).exists():
        log.debug("batch existed")
        raise serializers.ValidationError({"batch": "the batch is existed"})

    new_week_supply = validated_data.get('week_supply', 1)
    cycle_week = validated_data.get('cycle_week')
    start_date = validated_data.get('start_date')

    if cycle_week is None:
        validated_data['cycle_week'] = get_cycle_week_from_date(start_date)

    validated_data['last_modified_by'] = staff
    
    try:
        log.debug("creating patient_batch")
        new_batch = PatientBatch(**validated_data)
        # Assign staff as the history tracking user
        new_batch._history_user = staff

        new_batch.save()
        log.debug(f"patient_batch id:{new_batch.id} is created")
        
        log.debug("creating packs")
        pack_list = []
        if packs_data:
            # 模式 A：使用前端自定義的 packs 與日期
            for idx, p in enumerate(packs_data):
                pack_list.append(
                    Pack(
                        batch=new_batch,
                        pack_number=p.get('pack_number', idx + 1),
                        start_date=p.get('start_date'),
                        is_packed=p.get('is_packed', False),
                    )
                )
        else:
            # 模式 B：自動依據 start_date 與 week_supply 產生（每包 +7 天）
            for num in range(1, int(new_week_supply) + 1):
                pack_date = None
                if start_date:
                    pack_date = start_date + timedelta(days=(num - 1) * 7)
                
                pack_list.append(
                    Pack(
                        batch=new_batch,
                        pack_number=num,
                        start_date=pack_date
                    )
                )

        Pack.objects.bulk_create(pack_list)
        # Log the successful creation of packs
        log.debug(f"Batch_id: {new_batch.id} - {len(pack_list)} packs are created")
        
        return new_batch
        
    except IntegrityError as e:
        log.warning(f"Integrity error in create_patient_batch: {e}")
        raise serializers.ValidationError({"patient_code": "Patient code already exists"})
        
    except serializers.ValidationError:
        raise
        
    except Exception as e:
        log.error(f"create_patient_batch failed: {e}", exc_info=True)
        raise

# ========================== Update PatientBatch =========================
def sync_packs(batch, packs_data):
    # 把 batch 的 packs 同步成 packs_data（不在陣列裡的就是刪除）。
    existing = {p.id: p for p in batch.packs.all()}   # get_queryset 有 prefetch，這份是本次 request 開始時的狀態
    kept_ids = set()
    next_number = max([p.pack_number for p in existing.values()], default=0)

    for item in packs_data:
        pack_id = item.get('id')

        if pack_id:
            if pack_id not in existing:
                raise serializers.ValidationError(
                    {"packs": f"Pack {pack_id} does not belong to this batch."}
                )
            pack = existing[pack_id]
            if 'start_date' in item:
                pack.start_date = item['start_date']
            if 'is_packed' in item:
                pack.is_packed = item['is_packed']
            pack.save(update_fields=['start_date', 'is_packed'])
            kept_ids.add(pack_id)
        else:
            next_number += 1
            new_pack = Pack.objects.create(
                batch=batch,
                pack_number=next_number,
                start_date=item.get('start_date'),
                is_packed=item.get('is_packed', False),
            )
            kept_ids.add(new_pack.id)

    batch.packs.exclude(id__in=kept_ids).delete()   # kept_ids 為空時等於全刪

# ========================== Archive / Rollover ==========================
BATCH_ROLLOVER_STAFF_ROLES = {Staff.Role.MANAGER, Staff.Role.ADMIN}


def is_batch_rollover_eligible(batch) -> bool:
    """Collected + (account payment or fully paid), and not already rolled over."""
    if batch.status != PatientBatch.Status.COLLECTED:
        return False
    if batch.has_new_batch or batch.archived_at is not None:
        return False
    if batch.is_account_payment:
        return True
    return batch.payment_status == PatientBatch.PaymentStatus.PAID


def get_next_batch_start_date(batch):
    """Next cycle starts one week after the last pack of the current batch."""
    pack_dates = [p.start_date for p in batch.packs.all() if p.start_date]
    if pack_dates:
        return max(pack_dates) + timedelta(days=7)
    if batch.start_date:
        return batch.start_date + timedelta(days=7 * max(batch.week_supply or 1, 1))
    return None


def archive_batch_and_create_next(batch_id, staff=None):
    """
    Atomically archive one batch and create its next-cycle TODO batch.

    Safe to call from a view or a scheduled task: the row is locked with
    select_for_update() and has_new_batch is re-checked inside the transaction,
    so a concurrent or repeated call cannot create two next batches.
    Returns (archived_batch, new_batch).
    """
    with transaction.atomic():
        try:
            batch = (
                PatientBatch.objects.select_for_update()
                .select_related('patient')
                .prefetch_related('packs')
                .get(pk=batch_id)
            )
        except PatientBatch.DoesNotExist:
            raise serializers.ValidationError({"batch": "Batch not found."})

        # Re-check under the row lock (schedule + manual click can race).
        if batch.has_new_batch or batch.status == PatientBatch.Status.ARCHIVED:
            raise serializers.ValidationError(
                {"batch": "This batch has already been archived and rolled over."}
            )

        if not is_batch_rollover_eligible(batch):
            raise serializers.ValidationError(
                {"batch": "Only collected batches that are fully paid can be archived."}
            )

        next_start_date = get_next_batch_start_date(batch)

        if next_start_date and PatientBatch.objects.filter(
            patient=batch.patient,
            start_date=next_start_date,
        ).exclude(status=PatientBatch.Status.ARCHIVED).exists():
            raise serializers.ValidationError(
                {"batch": "A next batch for this patient already exists."}
            )

        new_batch = PatientBatch(
            patient=batch.patient,
            week_supply=batch.week_supply,
            notes=batch.notes,
            cycle_week=batch.cycle_week,          # or get_cycle_week_from_date(next_start_date) if yours is date-driven
            start_date=next_start_date,
            status=PatientBatch.Status.TODO,
            after_reject_status=PatientBatch.AfterRejectStatus.NONE,
            rejection_reason=None,
            is_account_payment=batch.is_account_payment,
            payment_status=PatientBatch.PaymentStatus.UNPAID,
            has_invoice=False,
            has_reminder=False,
            last_modified_by=staff,
            checked_by=None,
            checked_at=None,
            collected_at=None,
            paid_at=None,
            has_new_batch=False,
            archived_at=None,
        )
        if staff is not None:
            new_batch._history_user = staff
        new_batch.save()

        pack_count = batch.packs.count() or (batch.week_supply or 1)
        packs = []
        for num in range(1, int(pack_count) + 1):
            pack_start = (
                next_start_date + timedelta(days=7 * (num - 1))
                if next_start_date else None
            )
            packs.append(Pack(
                batch=new_batch,
                pack_number=num,
                start_date=pack_start,
                is_packed=False,
            ))
        Pack.objects.bulk_create(packs)

        batch.status = PatientBatch.Status.ARCHIVED
        batch.has_new_batch = True
        batch.archived_at = timezone.now()
        if staff is not None:
            batch.last_modified_by = staff
            batch._history_user = staff
        batch.save(update_fields=[
            'status', 'has_new_batch', 'archived_at',
            'last_modified_by', 'updated_at',
        ])

        log.info(
            f"Batch {batch.id} archived by {staff or 'system'}; "
            f"new batch {new_batch.id} created with {len(packs)} packs"
        )
        return batch, new_batch

def update_patient_batch(instance, validated_data, request):
    log.debug(f"update_patient start - instance ID: {instance.id}, Patient Code: {instance.patient.patient_code}")
    log.debug("update_patient_batch - validate request data/authorization")
    pharmacy, staff = valid_manage_patient_request(request, validated_data, instance)
    log.debug("update_patient_batch - request has been validated")

    # Check for PII content in notes
    notes = validated_data.get('notes')
    if notes:
        try:
            check_result = process_secure_pending_text_pipeline(None, notes)

            if check_result is not True:
                reason = check_result.get("reason", "Detected sensitive or prohibited PII content.")
                log.warning(f"PII Check Failed for Staff {staff.id}: {reason}")

                raise serializers.ValidationError({
                    "notes": f"Content failed security inspection: {reason}"
                })

        except serializers.ValidationError:
            raise

        except Exception as e:
            log.error(f"Attachment decryption failed for Staff {staff.id}: {str(e)}")
            raise serializers.ValidationError({"notes": "Invalid or corrupted encrypted payload."})
        
    checked_by = validated_data.get('checked_by')
    if checked_by is not None and checked_by.pharmacy != pharmacy:
        raise serializers.ValidationError({"checked_by": "Unauthorized access"})
    
    if checked_by and not instance.checked_at:
        validated_data['checked_at'] = timezone.now()
    
    curr_status = instance.status
    new_status = validated_data.get('status')
    new_after_reject_status = validated_data.get('after_reject_status', instance.after_reject_status)
    curr_payment_status = instance.payment_status
    new_payment_status = validated_data.get('payment_status')
    colleted_at = validated_data.get('colleted_at')
    paid_at = validated_data.get('paid_at')

    if new_status is not None:
        if new_status >= PatientBatch.Status.PENDING_PHARMACIST_CHECK and not instance.is_all_packs_completed:
            raise serializers.ValidationError({"packs": "Invalid status to update"})
        
        if staff.role not in CAN_CHECK_SCRIPT:
            if new_status in PHARMACIST_ONLY_STATUS and curr_status < PatientBatch.Status.REJECTED:
                raise serializers.ValidationError({"status": "Access Denied. Pharmacists only."})
            elif new_status == PatientBatch.Status.REJECTED and curr_status >= PatientBatch.Status.READY_FOR_DOCUMENTS:
                raise serializers.ValidationError({"status": "Access Denied. Pharmacists only."})
            elif curr_status == PatientBatch.Status.REJECTED:
                raise serializers.ValidationError({"status": "Unauthorized status update."})
            
        if curr_status == PatientBatch.Status.READY_FOR_DOCUMENTS and new_status > PatientBatch.Status.READY_FOR_DOCUMENTS:
            if not validated_data.get('has_reminder', instance.has_reminder):
                raise serializers.ValidationError({"documents": "Documents is required."})
            if not validated_data.get('has_invoice', instance.has_invoice):
                raise serializers.ValidationError({"invoice": "Invoice is required."})
            
        if new_status == PatientBatch.Status.REJECTED:
            if not validated_data.get('rejection_reason', instance.rejection_reason):
                raise serializers.ValidationError({"rejection_reason": "Reason is required when rejecting a batch."})
            
        if new_status >= PatientBatch.Status.READY_FOR_DOCUMENTS:
            validated_data.pop('rejection_reason', None)
            if instance.after_reject_status > PatientBatch.AfterRejectStatus.NONE:
                validated_data['after_reject_status'] = PatientBatch.AfterRejectStatus.NONE

        if new_status == PatientBatch.Status.COLLECTED:
            if instance.payment_status == PatientBatch.PaymentStatus.NONE:
                validated_data['payment_status'] = PatientBatch.PaymentStatus.UNPAID

                if not colleted_at:
                    validated_data['collected_at'] = timezone.now()

    if new_status and curr_status:
        if curr_status == PatientBatch.Status.COLLECTED and new_status < PatientBatch.Status.COLLECTED:
            if instance.payment_status > PatientBatch.PaymentStatus.NONE:
                validated_data['payment_status'] = PatientBatch.PaymentStatus.NONE

            for field in ('collected_at', 'paid_at'):
                if getattr(instance, field, None):
                    validated_data[field] = None

        if curr_status >= PatientBatch.Status.READY_FOR_DOCUMENTS and new_status < PatientBatch.Status.READY_FOR_DOCUMENTS:
            validated_data['checked_by'] = None
            validated_data['has_invoice'] = False
            validated_data['has_reminder'] = False

    if new_after_reject_status and new_after_reject_status > PatientBatch.AfterRejectStatus.NONE and curr_status is not PatientBatch.Status.REJECTED:
        raise serializers.ValidationError({"after_reject_status": "Invalid status update."})

    if new_payment_status and new_payment_status > PatientBatch.PaymentStatus.UNPAID and curr_status != PatientBatch.Status.COLLECTED:
        raise serializers.ValidationError({"payment_status" : "Invalid payment status update"})

    if new_payment_status and curr_payment_status:
        if curr_payment_status not in {PatientBatch.PaymentStatus.NONE, PatientBatch.PaymentStatus.PAID} and \
        new_payment_status == PatientBatch.PaymentStatus.PAID and not paid_at:
            validated_data['paid_at'] = timezone.now()

        if new_payment_status == PatientBatch.PaymentStatus.UNPAID and curr_payment_status == PatientBatch.PaymentStatus.PAID:
            validated_data['paid_at'] = None

    validated_data['last_modified_by'] = staff

    packs_data = validated_data.pop('packs', None)

    pack_lock_status = PatientBatch.Status.PENDING_PHARMACIST_CHECK
    if packs_data is not None and (
        instance.status >= pack_lock_status
        or (new_status is not None and new_status >= pack_lock_status)
    ):
        raise serializers.ValidationError({
            "packs": "Packs can no longer be changed once the batch has reached Pending Pharmacist Check."
        })

    try:
        with transaction.atomic():
            for attr, value in validated_data.items():
                setattr(instance, attr, value)

            instance._history_user = staff
            instance.save()

            if packs_data is not None:
                sync_packs(instance, packs_data)
                instance._prefetched_objects_cache = {}   # 讓回傳看到新的 packs

        log.info(f"update_patient succeed - member updated: {instance.id}")
        return instance

    except Exception as e:
        log.error(f"update_patient failed - instance ID: {instance.id}: {e}", exc_info=True)
        raise

# ========================== Create Pack =========================
def create_pack(validated_data, request):
    log.info(f"create_pack process begin")
    log.debug("create_packs - validate request data/authorization")
    valid_manage_request(request)
    log.debug("create_packs - request has been validated")
    
    batch = validated_data.get('batch', None)
    
    max_num = Pack.objects.filter(batch=batch).aggregate(
        Max('pack_number'))['pack_number__max'] or 0
    
    next_num = max_num + 1
    validated_data['pack_number'] = next_num

    pack = Pack.objects.create(**validated_data)
    log.info(f"create_pack succeed - pack_number: {pack.pack_number}")
    return pack

# ========================== Update Pack =========================
def update_pack(instance, validated_data, request):
    log.debug("update_pack - validate request data/authorization")
    valid_manage_request(request)
    log.debug("update_pack - request has been validated")

    try:
        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        instance.save()

        log.info(f"update_pack succeed - pack_id: {instance.id}")
        return instance

    except Exception as e:
        log.error(f"update_pack failed - pack_id: {instance.id}: {e}", exc_info=True)
        raise

# ========================== Delete Pack =========================
def delete_pack_and_reorder(instance, request):
    log.debug("delete_pack_and_reorder - validate request data/authorization")
    valid_manage_patient_request(request)
    log.debug("delete_pack_and_reorder - request has been validated")

    batch = instance.batch
    delete_number = instance.pack_number

    with transaction.atomic():

        instance.delete()

        Pack.objects.filter(
            batch=batch,
            pack_number__gt=delete_number
        ).update(
            pack_number=F('pack_number') - 1
        )

# ============================ History ============================
def recent_histories(obj):
    # 原本是 list(obj.history.all()) 再切 [1:4]：等於把該 batch 整份歷史
    # （實測單筆最多 366 列）全載進記憶體只為了留 3 筆。改成 DB 端 LIMIT/OFFSET，
    # 並 join history_user，避免每一列歷史再查一次 staff。
    histories = (
        obj.history
        .select_related('history_user')
        .order_by('-history_date', '-history_id')[1:4]
    )
    log.debug("return 3 histories")
    return list(histories)

# ========================== Create Batch Attachment =========================
def create_batch_attachment(validated_data, staff, attachment):
    attachment.update(celery_status=BatchAttachment.Status.PROCESSING)

    note = validated_data.get('note')
    if note:
        try:
            check_result = process_secure_pending_text_pipeline(None, note)

            if check_result is not True:
                reason = check_result.get("reason", "Detected sensitive or prohibited PII content.")
                log.warning(f"PII Check Failed for Staff {staff.id}: {reason}")

                attachment.update(
                    celery_status = BatchAttachment.Status.FAILURE,
                    error_message = f"Content failed security inspection: {reason}"
                )

                raise serializers.ValidationError({
                    "note": f"Content failed security inspection: {reason}"
                })

        except serializers.ValidationError:
            raise

        except Exception as e:
            err_msg = f"Attachment decryption or processing failed: {str(e)}"
            log.error(f"Attachment decryption failed for Staff {staff.id}: {str(e)}")

            attachment.update(
                celery_status = BatchAttachment.Status.FAILURE,
                error_message = err_msg
            )

            raise serializers.ValidationError({"note": "Invalid or corrupted encrypted payload."})


    image_base64 = validated_data.get('image_base64')
    if image_base64:
        image_base64 = image_base64.split(";base64,")[1]
        try:
            # The pipeline decrypts the payload itself; passing pre-decrypted text here
            # made it decrypt twice and fail with "Invalid CryptoJS AES header".
            check_result = process_secure_image_attachment_pipeline(None, image_base64)

            if check_result is not True:
                reason = check_result.get("reason", "Detected sensitive or prohibited PII content.")
                log.warning(f"PII Check Failed for Staff {staff.id}: {reason}")
                
                attachment.update(
                    celery_status = BatchAttachment.Status.FAILURE,
                    error_message = f"Content failed security inspection: {reason}"
                )

                raise serializers.ValidationError({
                    "image_base64": f"Content failed security inspection: {reason}"
                })
            
        except serializers.ValidationError:
            raise  # Re-raise DRF validation error directly
        
        except Exception as e:
            err_msg = f"Attachment decryption or processing failed: {str(e)}"
            log.error(f"Attachment decryption failed for Staff {staff.id}: {str(e)}")

            attachment.update(
                celery_status = BatchAttachment.Status.FAILURE,
                error_message = err_msg
            )

            raise serializers.ValidationError({"image_base64": "Invalid or corrupted encrypted payload."})
        
    

    attachment.update(
        checked_at=datetime.now(),
        is_pii_passed=True,
        celery_status=BatchAttachment.Status.SUCCESS,
        **validated_data
    )

    return attachment

# ========================== Serializer Services =========================

# ========================== View Services =========================
# ========================== BatchAttachmentVIewSet =========================
def create_celery_tasks(pharmacy, staff, validated_data):
    """電腦端（JWT）與手機 QR（簽章 token）共用；staff 一律必填。"""
    if not pharmacy or not staff or not staff.is_active or staff.pharmacy_id != pharmacy.id:
        raise PermissionDenied("Unauthorized: a valid staff identity is required.")

    if staff.role not in CAN_UPLOAD_BASE64_IMG:
        raise serializers.ValidationError(
            {"image_base64": "Your role is not authorized to upload encrypted attachments."}
        )

    image_base64 = validated_data.get('image_base64')
    if not image_base64:
        raise serializers.ValidationError(
            {"image_base64": "'image_base64' must be provided."}
        )
    if len(image_base64) > MAX_IMAGE_BASE64_CHARS:
        raise serializers.ValidationError({"image_base64": "Image payload is too large."})

    batch = validated_data.pop('batch')
    if batch.patient.pharmacy_id != pharmacy.id:
        raise PermissionDenied("Unauthorized: batch does not belong to this pharmacy.")

    attachment = BatchAttachment.objects.create(
        batch=batch,
        uploaded_by=staff,
        celery_status=BatchAttachment.Status.PENDING,
    )

    task = async_create_attachment_task.delay(
        validated_data=validated_data,
        pharmacy_id=pharmacy.id,
        staff_id=staff.id,
        attachment_id=attachment.id,
        batch_id=batch.id,          # ← 明確傳，task 不再 pop
    )

    attachment.celery_task_id = task.id
    attachment.save(update_fields=['celery_task_id'])
    return task.id