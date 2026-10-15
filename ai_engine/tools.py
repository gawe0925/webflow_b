from django.db.models import F, Q
from websterpak.models import Staff
from datetime import date, timedelta, datetime
from websterpak.models import PatientBatch, Patient

today = date.today()
STATUS_CHOICE_MAP = {label.lower(): value for value, label in PatientBatch.Status.choices}
CAN_VIEW_ROLE = {
    Staff.Role.ADMIN,
    Staff.Role.PHARMACIST,
    Staff.Role.MANAGER,
    Staff.Role.DISPENSER
}

def _calculate_batch_overdue_status(
        queryset, today, 
        start_date_after: str = None, 
        start_date_before: str = None, 
        target_status: str = None, 
        exclude_status: str = None, 
        is_overdue: bool = None,
):

    start_date_after = datetime.strptime(start_date_after, '%Y-%m-%d').date() if start_date_after else None
    start_date_before = datetime.strptime(start_date_before, '%Y-%m-%d').date() if start_date_before else None

    date_query = Q()
    if start_date_after:
        date_query &= Q(start_date__gte=start_date_after)
    if start_date_before:
        date_query &= Q(start_date__lte=start_date_before)
    
    if date_query:
        queryset = queryset.filter(date_query)

    if target_status:
        status_int = STATUS_CHOICE_MAP.get(target_status.lower()) if isinstance(target_status, str) else target_status
        if status_int is not None:
            queryset = queryset.filter(status=status_int)

    if exclude_status:
        exclude_int = STATUS_CHOICE_MAP.get(exclude_status.lower()) if isinstance(exclude_status, str) else exclude_status
        if exclude_int is not None:
            queryset = queryset.exclude(status=exclude_int)

    if is_overdue:
        queryset = queryset.filter(start_date__lt=today).exclude(status=7)

    return queryset

def search_websterpaks(
        pharmacy,
        staff,
        today=today,
        status_name: str = None,
        input_patient_code: str = None,
        week_supply: int = None,
        patient_has_pak_fee: bool = None,
        patient_is_active: bool = None,
        start_date_after: str = None,
        start_date_before: str = None,
        target_status: str = None, 
        exclude_status: str = None,
        is_overdue: bool = None,
        ):
    
    if staff.role not in CAN_VIEW_ROLE:
        return f"Error: 'Staff Role:{staff.role} is unauthorized'"
    
    queryset = PatientBatch.objects.select_related('patient').filter(patient__pharmacy=pharmacy)

    if status_name:
        target_int = STATUS_CHOICE_MAP.get(status_name.lower())
        if target_int is not None:
            queryset = queryset.filter(status=target_int)
        else:
            return f"Error: '{status_name}' is an invalid status."

    if input_patient_code:
        queryset = queryset.filter(patient__patient_code=input_patient_code.upper())

    if week_supply:
        queryset = queryset.filter(week_supply=week_supply)

    if patient_has_pak_fee is not None:
        queryset = queryset.filter(patient__has_pak_fee=patient_has_pak_fee)

    if patient_is_active is not None:
        queryset = queryset.filter(patient__is_active=patient_is_active)

    if any(v is not None for v in (start_date_after, start_date_before, target_status, exclude_status, is_overdue)):
        queryset = _calculate_batch_overdue_status(
            queryset, today, start_date_after, start_date_before, 
            target_status, exclude_status, is_overdue
        )
    
    return [
        {
            "patient_id": batch.id,
            "patient_code": batch.patient.patient_code,
            "status": batch.get_status_display(),
            "patient_is_active": batch.patient.is_active,
            "patient_has_pak_fee": batch.patient.has_pak_fee
        }
        for batch in queryset
    ]

def search_patients(
        pharmacy,
        staff,
        keyword: str = None, 
        has_pak_fee: bool = None, 
        is_active: bool = None
        ):
    
    if staff.role not in CAN_VIEW_ROLE:
        return f"Error: 'Staff Role:{staff.role} is unauthorized'"
    
    auth_pharmacy = getattr(pharmacy, 'has_authorized', None)

    if not auth_pharmacy:
        return "Error: Unauthorized pharmacy"
    
    queryset = Patient.objects.filter(pharmacy=pharmacy)

    if not queryset:
        return "Error: Unauthorized request"

    if keyword:
        # Fixed typo: __incontains -> __icontains
        queryset = queryset.filter(patient_code=keyword.upper())

    if has_pak_fee is not None:
        queryset = queryset.filter(has_pak_fee=has_pak_fee)

    if is_active is not None:
        queryset = queryset.filter(is_active=is_active)

    # Convert queryset to a list of dictionaries for safe handling
    return list(queryset.values('id', 'patient_code', 'has_pak_fee', 'is_active'))

def search_packs(
        pharmacy,
        staff,
        batch_id:int = None,
        pack_number:int = None,
        barcode:str = None,
        is_packed:bool = None,
        patient_code:str = None,
):
    
    if staff.role not in CAN_VIEW_ROLE:
        return f"Error: 'Staff Role:{staff.role} is unauthorized'"