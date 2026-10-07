import logging
from rest_framework import serializers
from .models import *
from django.db import IntegrityError

log = logging.getLogger(__name__)

CAN_VIEW_ROLE = ['Admin', 'Pharmacist', 'Manager', 'Dispenser']

# ========================== Create Staff =========================
def create_staff(validated_data, request):
    log.info(f"create_staff process begin")
    pharmacy = request.pharmacy
    user = request.staff

    if not pharmacy.has_authorized:
        log.debug("Pharmacy license unauthorized")
        raise serializers.ValidationError({"Pharmacy License": "Unauthorized"})
    
    # 修正位元運算子 or 為邏輯運算子 or，避免位元運算優先權問題
    if not (user and (user.is_admin or user.is_manager)):
        log.debug("requested_user unauthorized")
        raise serializers.ValidationError({"requested_user": "Unauthorized"})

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
def validate_deactivation(instance, requested_user, validated_data):
    log.debug(f"validate_deactivation start - instance: {instance}, requested_user: {requested_user}")
    if not requested_user:
        raise serializers.ValidationError({"requested_user": "Unauthorized"})

    if validated_data.get('is_active', True) is False:
        if instance.is_admin:
            raise serializers.ValidationError({"is_active": "Cannot deactivate admin accounts"})
        if not (requested_user.is_admin or requested_user.is_manager):
            raise serializers.ValidationError({"is_active": "Unauthorized"})
        if instance == requested_user:
            raise serializers.ValidationError({"is_active": "Cannot deactivate yourself"})

    log.debug("validate_deactivation finished")

def validate_role_update(instance, requested_user, validated_data):
    log.debug(f"validate_role_update start - instance: {instance}, requested_user: {requested_user}")

    # 1. 未認證的操作人員
    if not requested_user:
        raise serializers.ValidationError({"detail": "Staff authentication required"})

    new_role = validated_data.get('role', None)

    if new_role is not None:
        # 2. 不能修改 Admin 的角色
        if instance.is_admin:
            raise serializers.ValidationError({"role": "Cannot update admin role"})

        # 3. 只有 Admin 或 Manager 才可以修改角色
        if not (requested_user.is_admin or requested_user.is_manager):
            raise serializers.ValidationError({"role": "Unauthorized to update staff role"})

        # 4. Manager 不能修改自己的角色
        if instance == requested_user and not requested_user.is_admin:
            raise serializers.ValidationError({"role": "Managers cannot change their own role"})

        # 5. 安全地驗證 role 是否在合法 Choices 中，防止無效 input 導致 Crash
        valid_roles = [choice[0] for choice in Staff.Role.choices]
        if new_role not in valid_roles:
            raise serializers.ValidationError({"role": f"Invalid role choice. Valid options are: {valid_roles}"})

        # 6. 安全更新 can_view_all 權限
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
    
    if not (user and (user.is_admin or user.is_manager)):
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
    pharmacy = request.pharmacy
    user = request.staff

    new_week_supply = validated_data.get('week_supply', None)
    new_start_date = validated_data.get('start_date', None)
    if not new_week_supply:
        log.debug("week_supply is required")
        raise serializers.ValidationError({"week_supply": "week_supply is required"})
    elif not new_start_date:
        log.debug("start_date is required")
        raise serializers.ValidationError({"start_date": "start_date is required"})
    
    validated_data['patient_code'] = int(new_week_supply)

    if not pharmacy.has_authorized:
        log.debug("Pharmacy license unauthorized")
        raise serializers.ValidationError({"Pharmacy License": "Unauthorized"})
    
    if not (user and (user.is_admin or user.is_manager)):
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

# ========================== Update PatientBatch =========================
def update_patient_batch(instance, validated_data):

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

# ============================ History ============================
def recent_histories(obj):
    all_histories = list(obj.history.all())

    if len(all_histories) <= 1:
        log.debug(f"{obj}'s history less than 3")
        return []
    log.debug("return 3 histories")
    return all_histories[1:4]