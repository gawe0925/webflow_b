from django.db.models import Q
from websterpak.models import Staff
from datetime import date, datetime
from websterpak.models import PatientBatch, Patient
# Pydantic
from pydantic import BaseModel, Field
from typing import Optional

today = date.today()
STATUS_CHOICE_MAP = {label.lower(): value for value, label in PatientBatch.Status.choices}
CAN_VIEW_ROLE = {
    Staff.Role.ADMIN,
    Staff.Role.PHARMACIST,
    Staff.Role.MANAGER,
    Staff.Role.DISPENSER
}


# ======================= Pydantic Validate =======================
# 1. Validation schema for searching pharmacy patient batches (Webster-pak)
class SearchWebsterPaksArgs(BaseModel):
    status_name: Optional[str] = Field(
        None, 
        description="The target status name of the batch. Case-insensitive. Valid options include: TODO, ON_HOLD, PACKING_IN_PROGRESS, PENDING_PHARMACIST_CHECK, REJECTED, READY_FOR_DOCUMENTS, READY_FOR_COLLECTION, COLLECTED. Map user colloquial status terms to these exact standard names."
    )
    input_patient_code: Optional[str] = Field(
        None, 
        description="Specific patient code, e.g., 'B14' or 'A19', extracted from user queries to precisely filter batches for that specific patient."
    )
    week_supply: Optional[int] = Field(
        None, 
        description="Supply period in weeks as an integer. Map natural language expressions like '2週', '雙週', 'two weeks', or 'bi-weekly' strictly to integer 2; '1週' or 'weekly' to 1; '4週' or 'monthly' to 4."
    )
    patient_has_pak_fee: Optional[bool] = Field(
        None, 
        description="Filter by whether the patient is required to pay a packaging fee. True or False."
    )
    patient_is_active: Optional[bool] = Field(
        None, 
        description="Filter by whether the patient account is active. True or False."
    )
    start_date_after: Optional[str] = Field(
        None, 
        description="Lower bound for the batch start date (inclusive), formatted strictly as YYYY-MM-DD."
    )
    start_date_before: Optional[str] = Field(
        None, 
        description="Upper bound for the batch start date (inclusive), formatted strictly as YYYY-MM-DD."
    )
    target_status: Optional[str] = Field(
        None, 
        description="Target status name used for advanced overdue or specific status calculation."
    )
    exclude_status: Optional[str] = Field(
        None, 
        description="Batch status name to exclude from the results."
    )
    is_overdue: Optional[bool] = Field(
        None, 
        description="If set to True, filters for overdue batches where the start date is earlier than today and status is not collected."
    )
    # Ensure that additional properties are forbidden when converted to JSON Schema
    model_config = {
        "extra": "forbid"
    }


# 2. Validation schema for searching patient profiles
class SearchPatientsArgs(BaseModel):
    keyword: Optional[str] = Field(
        None, 
        description="Patient code keyword for searching, e.g., 'B14' or 'A19'."
    )
    has_pak_fee: Optional[bool] = Field(
        None, 
        description="Filter patients by whether they have a package fee enabled. True or False."
    )
    is_active: Optional[bool] = Field(
        None, 
        description="Filter patients by active status. True or False."
    )
    # Ensure that additional properties are forbidden when converted to JSON Schema
    model_config = {
        "extra": "forbid"
    }


# 3. Validation schema for searching individual packs
class SearchPacksArgs(BaseModel):
    batch_id: Optional[int] = Field(
        None, 
        description="The associated database ID of the patient batch."
    )
    pack_number: Optional[int] = Field(
        None, 
        description="The sequence number of the pack within the batch (e.g., 1, 2, 3...)."
    )
    barcode: Optional[str] = Field(
        None, 
        description="The unique physical barcode string printed on the pack label."
    )
    is_packed: Optional[bool] = Field(
        None, 
        description="Filter by whether the pack has been marked as packed. True or False."
    )
    patient_code: Optional[str] = Field(
        None, 
        description="Patient code to track packs belonging to a specific patient."
    )
    # Ensure that additional properties are forbidden when converted to JSON Schema
    model_config = {
        "extra": "forbid"
    }


#  for pii check
class PIICheckResult(BaseModel):
    is_safe: bool = Field(..., description="Whether the content is safe, compliant, and free of sensitive PII or prohibited content.")
    reason: str = Field(..., description="Brief reason if unsafe or non-compliant; fill with 'Passed' if safe.")
    
# ======================= Pydantic Validate =======================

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