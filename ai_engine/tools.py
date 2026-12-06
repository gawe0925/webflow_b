from django.db.models import Q
from websterpak.models import Staff
from datetime import date, datetime
from websterpak.models import PatientBatch, Patient, Pack
# Pydantic
from pydantic import BaseModel, Field
from typing import Optional

today = date.today()


def _build_status_map():
    """
    同時接受 enum 名稱 (PACKING_IN_PROGRESS) 與顯示名稱 (Packing in Progress)。

    schema 的 description 與 system prompt 都叫模型傳 enum 名稱，但原本的 map
    只收顯示名稱，所以 8 個狀態裡有 5 個（ON_HOLD、PACKING_IN_PROGRESS、
    PENDING_PHARMACIST_CHECK、READY_FOR_DOCUMENTS、READY_FOR_COLLECTION）
    永遠被判成 invalid status，模型只能瞎猜重試、白白燒掉輪數與 token。
    """
    mapping = {}
    for value, label in PatientBatch.Status.choices:
        mapping[label.lower()] = value
        mapping[PatientBatch.Status(value).name.lower()] = value
    return mapping


STATUS_CHOICE_MAP = _build_status_map()
VALID_STATUS_NAMES = ", ".join(choice.name for choice in PatientBatch.Status)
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
        # COLLECTED = 8。原本排除 7 (READY_FOR_COLLECTION) 會把「已領走」
        # 的 batch 也算成逾期。
        queryset = queryset.filter(start_date__lt=today).exclude(
            status=PatientBatch.Status.COLLECTED
        )

    return queryset

def search_websterpaks(
        pharmacy,
        staff,
        today=None,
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

    # module 層級的 today 是 import 時算出來的；runserver 活過午夜後 overdue
    # 判斷就會全部偏掉，所以一律在呼叫當下取日期。
    today = today or date.today()

    queryset = PatientBatch.objects.select_related('patient').\
        filter(
            patient__pharmacy=pharmacy,
            status__lt=PatientBatch.Status.ARCHIVED
        ).order_by('start_date', 'id')

    if status_name:
        target_int = STATUS_CHOICE_MAP.get(status_name.lower())
        if target_int is not None:
            queryset = queryset.filter(status=target_int)
        else:
            return (
                f"Error: '{status_name}' is an invalid status. "
                f"Valid options: {VALID_STATUS_NAMES}."
            )

    if input_patient_code:
        queryset = queryset.filter(patient__patient_code=input_patient_code.upper())

    if week_supply:
        queryset = queryset.filter(week_supply=week_supply)

    if patient_has_pak_fee is not None:
        queryset = queryset.filter(patient__has_pak_fee=patient_has_pak_fee)

    if patient_is_active is not None:
        queryset = queryset.filter(patient__is_active=patient_is_active)

    # target_status / exclude_status 傳錯名字原本會被靜默忽略，模型以為有篩選、
    # 實際拿到全部資料 —— 這比報錯還危險。
    for field_name, value in (("target_status", target_status), ("exclude_status", exclude_status)):
        if value and str(value).strip().lower() not in STATUS_CHOICE_MAP:
            return (
                f"Error: '{value}' is an invalid {field_name}. "
                f"Valid options: {VALID_STATUS_NAMES}."
            )

    if any(v is not None for v in (start_date_after, start_date_before, target_status, exclude_status, is_overdue)):
        queryset = _calculate_batch_overdue_status(
            queryset, today, start_date_after, start_date_before, 
            target_status, exclude_status, is_overdue
        )
    
    total = queryset.count()
    rows = [
        {
            "batch_id": batch.id,
            "patient_code": batch.patient.patient_code,
            "status": batch.get_status_display(),
            "start_date": batch.start_date.isoformat(),
            "days_overdue": (today - batch.start_date).days if batch.start_date < today else 0,
            "patient_is_active": batch.patient.is_active,
            "patient_has_pak_fee": batch.patient.has_pak_fee,
        }
        for batch in queryset[:10]
    ]
    
    return {
        "total_matched": total,
        "returned": len(rows),
        "note": (
            None if total <= len(rows)
            else f"Only the first {len(rows)} of {total} rows are listed, ordered by start_date. "
                 "Use total_matched for counts; ask the user to narrow the filter to see the rest."
        ),
        "rows": rows,
    }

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

    queryset = Patient.objects.filter(pharmacy=pharmacy).order_by('patient_code')

    if keyword:
        # 原本是精確比對，使用者講 "B1" 就找不到 B14
        queryset = queryset.filter(patient_code__icontains=str(keyword).strip().upper())

    if has_pak_fee is not None:
        queryset = queryset.filter(has_pak_fee=has_pak_fee)

    if is_active is not None:
        queryset = queryset.filter(is_active=is_active)

    total = queryset.count()
    rows = [
        {
            "patient_id": row["id"],
            "patient_code": row["patient_code"],
            "has_pak_fee": row["has_pak_fee"],
            "is_active": row["is_active"],
        }
        for row in queryset.values('id', 'patient_code', 'has_pak_fee', 'is_active')[:10]
    ]

    return {
        "total_matched": total,
        "returned": len(rows),
        "note": (
            None if total <= len(rows)
            else f"Only the first {len(rows)} of {total} patients are listed. "
                 "Use total_matched for counts; narrow the filter to see the rest."
        ),
        "rows": rows,
    }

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

    today = date.today()

    queryset = Pack.objects.select_related('batch__patient').filter(
        batch__patient__pharmacy=pharmacy,
        batch__status__lt=PatientBatch.Status.ARCHIVED,
    ).order_by('batch__start_date', 'batch_id', 'pack_number')

    if batch_id is not None:
        queryset = queryset.filter(batch_id=batch_id)

    if pack_number is not None:
        queryset = queryset.filter(pack_number=pack_number)

    if barcode:
        queryset = queryset.filter(barcode=str(barcode).strip())

    if is_packed is not None:
        queryset = queryset.filter(is_packed=is_packed)

    if patient_code:
        queryset = queryset.filter(
            batch__patient__patient_code=str(patient_code).strip().upper()
        )

    total = queryset.count()
    rows = [
        {
            "pack_id": pack.id,
            "batch_id": pack.batch_id,
            "patient_code": pack.batch.patient.patient_code,
            "pack_number": pack.pack_number,
            "barcode": pack.barcode,
            "is_packed": pack.is_packed,
            "batch_status": pack.batch.get_status_display(),
            "days_overdue": (
                (today - pack.batch.start_date).days
                if pack.batch.start_date < today else 0
            ),
        }
        for pack in queryset[:10]
    ]

    return {
        "total_matched": total,
        "returned": len(rows),
        "note": (
            None if total <= len(rows)
            else f"Only the first {len(rows)} of {total} packs are listed. "
                 "Use total_matched for counts; narrow the filter to see the rest."
        ),
        "rows": rows,
    }
