from celery import shared_task
from django.conf import settings
from .models import Staff, PatientBatch, BatchAttachment
# Import your core service functions here
# from .services import create_batch_attachment_core_logic 

@shared_task
def async_create_attachment_task(
    validated_data,
    pharmacy_id: str,
    staff_id: str,
    attachment_id: str
):
    """
    Background task responsible for handling the full creation pipeline:
    1. Validates permissions and multi-tenant constraints.
    2. Decrypts payload (AES) if necessary.
    3. Triggers Google Vision OCR and AI PII audit.
    4. Performs final database insertion only after all security checks pass.
    """
    print(f"🚀 [Celery Worker] Starting full background creation & PII audit task...")
    
    try:
        # 🔑 The try block executes your heavy core service logic safely in the background,
        # protecting the main database from dirty writes and blocking HTTP requests.
        # create_batch_attachment_core_logic(validated_data_dict, staff_id, pharmacy_id)
        batch_id = validated_data.pop('batch')
        batch = PatientBatch.objects.filter(id=batch_id, patient__pharmacy=pharmacy_id).first()
        staff = Staff.objects.filter(id=staff_id).first()
        attachment = BatchAttachment.objects.filter(id=attachment_id)
        if not batch or not staff or not attachment:
            raise

        from .services import create_batch_attachment
        create_batch_attachment(validated_data, staff, attachment)
        print(f"✅ [Celery Worker] Background creation and AI audit completed successfully!")
        
    except Exception as e:
        print(f"❌ [Celery Worker] Background task failed with error: {e}")
        # Log the error or handle retry logic here if needed
        raise e