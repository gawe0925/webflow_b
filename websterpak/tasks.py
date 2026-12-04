import logging
from datetime import timedelta

from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

from celery import shared_task
from django.conf import settings
from .models import Staff, PatientBatch, BatchAttachment
# Import your core service functions here
# from .services import create_batch_attachment_core_logic 

log = logging.getLogger(__name__)

@shared_task
def async_create_attachment_task(
    validated_data,
    pharmacy_id: str,
    staff_id: int,
    attachment_id: str,
    batch_id: str,
):
    try:
        from .services import CAN_UPLOAD_BASE64_IMG, create_batch_attachment

        # staff 必須存在、屬於同一藥局、且仍啟用
        batch = PatientBatch.objects.filter(
            id=batch_id, patient__pharmacy_id=pharmacy_id
        ).first()

        staff = Staff.objects.filter(
            id=staff_id, pharmacy_id=pharmacy_id, is_active=True
        ).first()

        if batch is None or staff is None:
            raise ValueError(
                f"Attachment task rejected: batch={batch_id} "
                f"staff={staff_id} pharmacy={pharmacy_id}"
            )

        if staff.role not in CAN_UPLOAD_BASE64_IMG:
            raise ValueError(f"Staff {staff.id} role {staff.role} not allowed to upload.")

        attachment = BatchAttachment.objects.filter(id=attachment_id, batch=batch)
        if not attachment.exists():
            raise ValueError(f"Attachment {attachment_id} does not belong to batch {batch_id}")

        create_batch_attachment(validated_data, staff, attachment)

    except Exception as e:
        print(f"❌ [Celery Worker] Background task failed with error: {e}")
        raise
    
@shared_task(name='websterpak.archive_eligible_batches')
def archive_eligible_batches(grace_hours=48, limit=None):
    """
    掃描符合條件的 Collected batch 並封存、建立下一期。

    資格一律由 services.archive_batch_and_create_next() 在交易內重驗，
    這裡只負責挑候選，所以任務重跑或與手動操作撞在一起都不會產生重複資料。
    """
    from .services import archive_batch_and_create_next
    from rest_framework.exceptions import ValidationError as DRFValidationError

    cutoff = timezone.now() - timedelta(hours=grace_hours)

    # collected_at / paid_at 空值防呆：沒有時間戳就退回 updated_at（仍要求已超過 grace）
    due_condition = (
        Q(
            is_account_payment=True,
            collected_at__isnull=False,
            collected_at__lte=cutoff,
        )
        | Q(
            is_account_payment=True,
            collected_at__isnull=True,
            updated_at__lte=cutoff,
        )
        | Q(
            is_account_payment=False,
            payment_status=PatientBatch.PaymentStatus.PAID,
            paid_at__isnull=False,
            paid_at__lte=cutoff,
        )
        | Q(
            is_account_payment=False,
            payment_status=PatientBatch.PaymentStatus.PAID,
            paid_at__isnull=True,
            updated_at__lte=cutoff,
        )
    )

    candidates = (
        PatientBatch.objects
        .filter(
            status=PatientBatch.Status.COLLECTED,
            has_new_batch=False,
            archived_at__isnull=True,
        )
        .filter(due_condition)
        .order_by('id')
        .values_list('id', flat=True)
    )
    if limit:
        candidates = candidates[:int(limit)]

    archived = 0
    skipped = 0
    for batch_id in candidates:
        try:
            archive_batch_and_create_next(batch_id, staff=None)
            archived += 1
        except DRFValidationError as e:
            skipped += 1
            log.info(f"archive_eligible_batches skipped batch {batch_id}: {e.detail}")
        except Exception:
            skipped += 1
            log.exception(f"archive_eligible_batches failed on batch {batch_id}")

    log.info(f"archive_eligible_batches done: archived={archived}, skipped={skipped}")
    return {"archived": archived, "skipped": skipped}