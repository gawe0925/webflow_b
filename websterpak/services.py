import logging
from rest_framework import serializers
from .models import *
from django.db import IntegrityError
from django.db.models import Max
from django.db import transaction
from django.db.models import F

log = logging.getLogger(__name__)

CAN_VIEW_ROLE = {'Admin', 'Pharmacist', 'Manager', 'Dispenser'}
PATIENT_MANAGE_ROLE = {"ADMIN", "MANAGER", "PHARMACIST"}

def valid_manage_staff_request(request):
    pharmacy = request.pharmacy
    user = request.staff

    if not pharmacy.has_authorized:
        log.debug("Pharmacy license unauthorized")
        raise serializers.ValidationError({"Pharmacy License": "Unauthorized"})

    if not (user and (user.is_admin or user.is_manager)):
        log.debug("requested_user unauthorized")
        raise serializers.ValidationError({"requested_user": "Unauthorized"})
    
    return (pharmacy, user)
    
def valid_manage_patient_request(request):
    pharmacy = request.pharmacy
    user = request.staff

    if not pharmacy.has_authorized:
        log.debug("Pharmacy license unauthorized")
        raise serializers.ValidationError({"Pharmacy License": "Unauthorized"})
    
    if not (user and user.role in PATIENT_MANAGE_ROLE):
        log.debug("requested_user unauthorized")
        raise serializers.ValidationError({"requested_user": "Unauthorized"})
    
    return (pharmacy, user)

# ========================== Create Staff =========================
def create_staff(validated_data, request):
    log.info(f"create_staff process begin")
    pharmacy, _ = valid_manage_staff_request(request)

    validated_data['pharmacy'] = pharmacy
    pin_code = validated_data.pop('pin_code', None)
    if not pin_code:
        log.debug("pin_code is required")
        raise serializers.ValidationError({"pin_code": "pin_code is required"})
    
    # 🌟 1. 主動檢查是否已經存在重複的 staff_code（推薦）
    if Staff.objects.filter(pharmacy=pharmacy, staff_code=validated_data.get('staff_code')).exists():
        raise serializers.ValidationError({"staff_code": "Staff code already exists"})

    try:
        if not validated_data.get('role', None):
            raise serializers.ValidationError({"role": "role field is required"})
            
        if Staff(role=validated_data.get('role')).get_role_display() in CAN_VIEW_ROLE:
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
    _, user = valid_manage_staff_request(request)
    log.debug(f"validate_deactivation start - instance: {instance}, user: {user}")
    if not user:
        raise serializers.ValidationError({"user": "Unauthorized"})

    if validated_data.get('is_active', True) is False:
        if instance.is_admin:
            raise serializers.ValidationError({"is_active": "Cannot deactivate admin accounts"})

        if instance == user:
            raise serializers.ValidationError({"is_active": "Cannot deactivate yourself"})

    log.debug("validate_deactivation finished")

    log.debug(f"validate_role_update start - instance: {instance}, user: {user}")
    new_role = validated_data.get('role', None)

    if new_role is not None:
        if instance.is_admin:
            raise serializers.ValidationError({"role": "Cannot update admin role"})

        if instance == user and not user.is_admin:
            raise serializers.ValidationError({"role": "Managers cannot change their own role"})

        # 安全地驗證 role 是否在合法 Choices 中，防止無效 input 導致 Crash
        valid_roles = [choice[0] for choice in Staff.Role.choices]
        if new_role not in valid_roles:
            raise serializers.ValidationError({"role": f"Invalid role choice. Valid options are: {valid_roles}"})

        # 安全更新 can_view_all 權限
        # 直接使用 dict 比對，免去建立物件實例的開銷與風險
        role_display_map = dict(Staff.Role.choices)
        role_display_name = role_display_map.get(new_role)

        validated_data['can_view_all'] = (role_display_name in CAN_VIEW_ROLE)

    log.debug("validate_role_update finished")

def update_staff(instance, validated_data, pin_code=None):
    
    validated_data.pop('staff_code', None)
    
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
    pharmacy = request.pharmacy
    user = request.staff

    new_patient_code = validated_data.get('patient_code', None)
    if not new_patient_code:
        log.debug("Invalid patient_code")
        raise serializers.ValidationError({"patient_code": "Invalid patient_code"})
    
    validated_data['patient_code'] = new_patient_code.upper()

    if not pharmacy.has_authorized:
        log.debug("Pharmacy license unauthorized")
        raise serializers.ValidationError({"Pharmacy License": "Unauthorized"})
    
    if not (user and user.role in PATIENT_MANAGE_ROLE):
        log.debug("requested_user unauthorized")
        raise serializers.ValidationError({"requested_user": "Unauthorized"})
    
    validated_data['pharmacy'] = pharmacy

    if Patient.objects.filter(pharmacy=pharmacy, patient_code=validated_data.get('patient_code')).exists():
        raise serializers.ValidationError({"patient_code": "Patient code already exists"})
    
    try:
        new_patient = Patient(**validated_data)
        new_patient.save()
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
def update_patient(instance, validated_data):
    validated_data.pop('patient_code')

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
def create_patient_batch(validated_data, request):
    log.info(f"create_patient_batch process begin")
    pharmacy, _ = valid_manage_patient_request(request)

    new_week_supply = validated_data.get('week_supply', None)
    new_start_date = validated_data.get('start_date', None)
    patient_id = validated_data.get('patient', None)
    patient = Patient.objects.filter(pharmacy=pharmacy, patient=patient_id)
    if not new_week_supply:
        log.debug("week_supply is required")
        raise serializers.ValidationError({"week_supply": "week_supply is required"})
    elif not new_start_date:
        log.debug("start_date is required")
        raise serializers.ValidationError({"start_date": "start_date is required"})
    
    if not (patient_id or patient.exists()):
        log.debug("patient not existed")
        raise serializers.ValidationError({"patient": "patient not existed"})
    
    validated_data['week_supply'] = int(new_week_supply)
    validated_data['patient'] = patient
    
    try:
        new_batch = PatientBatch(**validated_data)
        new_batch.save()

        num = 1
        pack_list = []
        for _ in range(int(new_week_supply)):
            pack_list.append(
                Pack(batch=new_batch, pack_number=num)
            )
            num += 1
        print('??? ==========')
        a = Pack.objects.bulk_create(pack_list)
        print(a, 'ok ========')

        return new_batch
    except IntegrityError as e:
        log.warning(f"Integrity error in create_staff: {e}")
        raise serializers.ValidationError({"patient_code": "Patient code already exists"})
        
    except serializers.ValidationError:
        raise
        
    except Exception as e:
        log.error(f"create_patient failed: {e}", exc_info=True)
        raise

# ========================== Update PatientBatch =========================
def update_patient_batch(instance, validated_data, request):
    log.debug(f"update_patient start - instance: {instance.patient_code}")

    valid_manage_patient_request(request)

    try:
        for attr, value in validated_data.items():
            setattr(instance, attr, value)

        instance.save()

        log.info(f"update_patient succeed - member updated: {instance.patient_code}")
        return instance

    except Exception as e:
        log.error(f"update_patient failed - instance: {instance.patient_code}: {e}", exc_info=True)
        raise

# ========================== Create Pack =========================
def create_packs(validated_data, request):
    log.info(f"create_pack process begin")
    batch = validated_data.pop('batch', None)
    barcode = validated_data.pop('barcode', None)
    pharmacy = request.pharmacy
    user = request.staff
    
    if not batch:
        raise serializers.ValidationError({"batch": "batch is required"})
    
    if not pharmacy.has_authorized:
        log.debug("Pharmacy license unauthorized")
        raise serializers.ValidationError({"Pharmacy License": "Unauthorized"})
    
    if not (user and user.role in PATIENT_MANAGE_ROLE):
        log.debug("requested_user unauthorized")
        raise serializers.ValidationError({"requested_user": "Unauthorized"})
    
    max_num = Pack.objects.filter(batch=batch).aggregate(
        Max('pack_number'))['pack_number__max'] or 0
    
    next_num = max_num + 1

    pack = Pack.objects.create(
        batch=batch,
        pack_number=next_num,
        barcode=barcode
    )
    log.info(f"create_pack succeed - pack_number: {pack.pack_number}")
    return pack

# ========================== Delete Pack =========================
def delete_pack_and_reorder(instance, request):
    pharmacy = request.pharmacy
    user = request.staff

    if not pharmacy.has_authorized:
        log.debug("Pharmacy license unauthorized")
        raise serializers.ValidationError({"Pharmacy License": "Unauthorized"})
    
    if not (user and user.role in PATIENT_MANAGE_ROLE):
        log.debug("requested_user unauthorized")
        raise serializers.ValidationError({"requested_user": "Unauthorized"})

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
    all_histories = list(obj.history.all())

    if len(all_histories) <= 1:
        log.debug(f"{obj}'s history less than 3")
        return []
    log.debug("return 3 histories")
    return all_histories[1:4]