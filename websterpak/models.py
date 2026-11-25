from django.db import models
from django.contrib.auth.models import AbstractUser
from simple_history.models import HistoricalRecords
from django.contrib.auth.hashers import make_password, check_password


class Pharmacy(AbstractUser):
    email = models.EmailField(max_length=50, unique=True)
    pharmacy_name = models.CharField(max_length=100)
    code = models.CharField(max_length=10, unique=True)
    has_authorized = models.BooleanField(default=False)

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['username']

    def __str__(self):
        return f"Pharmacy:{self.pharmacy_name} - Email:{self.email}"


class Staff(models.Model):
    class Role(models.IntegerChoices):
        ADMIN = 1, 'Admin'
        PHARMACIST = 2, 'Pharmacist'
        MANAGER = 3, 'Manager'
        DISPENSER = 4, 'Dispenser'
        ASSISTANT = 5, 'Retail Assistant'

    pharmacy = models.ForeignKey(Pharmacy, on_delete=models.CASCADE, related_name='staffs')
    name = models.CharField(max_length=50)
    staff_code = models.CharField(max_length=10)
    # second login page password
    pin_code = models.CharField(max_length=128)
    
    # 資料庫存整數 SmallInteger
    role = models.SmallIntegerField(choices=Role.choices, default=Role.ASSISTANT)
    is_active = models.BooleanField(default=True)

    # the right to see dispensary kanban
    can_view_all = models.BooleanField(default=False)

    class Meta:
        unique_together = ('pharmacy', 'staff_code')

    def __str__(self):
        return f"[{self.staff_code}] {self.name} - {self.pharmacy.pharmacy_name}"

    # Helper Methods: PIN 碼加密與驗證
    def set_pin(self, raw_pin):
        self.pin_code = make_password(raw_pin)

    def check_pin(self, raw_pin):
        return check_password(raw_pin, self.pin_code)
    
    @property
    def is_admin(self):
        return self.role == self.Role.ADMIN
    
    @property
    def is_pharmacist(self):
        return self.role == self.Role.PHARMACIST
    
    @property
    def is_manager(self):
        return self.role == self.Role.MANAGER
    
    @property
    def is_dispenser(self):
        return self.role == self.Role.DISPENSER

    @property
    def is_assistant(self):
        return self.role == self.Role.ASSISTANT


class Patient(models.Model):
    pharmacy = models.ForeignKey(Pharmacy, on_delete=models.CASCADE, related_name='patients')
    patient_code = models.CharField(max_length=10)
    has_pak_fee = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['pharmacy', 'patient_code'], 
                name='unique_pharmacy_patient_code'
            )
        ]

    def __str__(self):
        return f"{self.patient_code} ({self.pharmacy.code})"


class PatientBatch(models.Model):
    # IntegerChoices for workflow status
    class Status(models.IntegerChoices):
        ON_HOLD = 1, 'On Hold'
        TODO = 2, 'TODO'
        PACKING_IN_PROGRESS = 3, 'Packing in Progress'
        PENDING_PHARMACIST_CHECK = 4, 'Pending Pharmacist Check'
        REJECTED = 5, 'Rejected'
        READY_FOR_DOCUMENTS = 6, 'Ready for Documents'
        READY_FOR_COLLECTION = 7, 'Ready for Collection'
        COLLECTED = 8, 'Collected'
        ARCHIVED = 9, 'Archived'

    # IntegerChoices for payment status
    class PaymentStatus(models.IntegerChoices):
        NONE = 1, 'None'
        UNPAID = 2, 'Unpaid'
        PAID = 3, 'Paid'

    class CycleWeek(models.IntegerChoices):
        ZONE_A = 1, 'Zone A (Week 1)'
        ZONE_B = 2, 'Zone B (Week 2)'
        ZONE_C = 3, 'Zone C (Week 3)'
        ZONE_D = 4, 'Zone D (Week 4)'

    class AfterRejectStatus(models.IntegerChoices):
        NONE = 0, 'None'                            # Normal (unaffected by rejection)
        PROCESSING = 1, 'Processing (Fixing)'       # Re-fixing after being rejected
        READY_FOR_RECHECK = 2, 'Ready for Recheck'  # Fixes completed, awaiting re-submission/review

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name='batches')
    week_supply = models.IntegerField(default=1)
    notes = models.TextField(null=True, blank=True, max_length=500)
    cycle_week = models.SmallIntegerField(null=True, blank=True, choices=CycleWeek.choices, default=CycleWeek.ZONE_A)
    start_date = models.DateField(null=True, blank=True)
    status = models.SmallIntegerField(choices=Status.choices, default=Status.TODO)
    after_reject_status = models.SmallIntegerField(choices=AfterRejectStatus.choices, default=AfterRejectStatus.NONE)
    rejection_reason = models.TextField(null=True, blank=True)
    is_account_payment = models.BooleanField(default=False)
    payment_status = models.SmallIntegerField(choices=PaymentStatus.choices, default=PaymentStatus.UNPAID)
    has_invoice = models.BooleanField(default=False)
    has_reminder = models.BooleanField(default=False, help_text="Repeats reminder or relative documents")
    
    # Tracking responsibility (null=True, on_delete=models.SET_NULL prevents losing logs if staff is deleted)
    last_modified_by = models.ForeignKey(Staff, on_delete=models.SET_NULL, null=True, blank=True)

    # Record which pharmacist check this batch
    checked_by = models.ForeignKey(Staff, on_delete=models.SET_NULL, null=True, blank=True, related_name='checked_batches', help_text="Pharmacist who performed the clinical sign-off")
    checked_at = models.DateTimeField(null=True, blank=True, help_text="Timestamp when the clinical sign-off was completed")

    collected_at = models.DateTimeField(null=True, blank=True, help_text="Timestamp when the batch has been collected")
    paid_at = models.DateTimeField(null=True, blank=True, help_text="Timestamp when the batch has been paid")

    # archived function
    has_new_batch = models.BooleanField(
        default=False,
        help_text="True once this batch has been rolled over into the next cycle",
    )
    archived_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp when this batch was archived and rolled over",
    )

    # Audit timestamps
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # django_simple_history to record updates, use Staff as history_user instead of Pharmacy model
    history = HistoricalRecords(user_model='websterpak.Staff')

    def get_history_user(self, request):
        # 專門為 API 管道服務：嚴格取用兩階段驗證過後的 request.staff
        if getattr(request, 'staff', None) is not None:
            return request.staff
        return None

    def __str__(self):
        return f"Batch #{self.id} | Patient: {self.patient.patient_code} | Status: {self.get_status_display()}"
    
    @property
    def is_all_packs_completed(self):
        packs = self.packs.all()
        if not packs.exists():
            return False
        return not packs.filter(is_packed=False).exists()


class Pack(models.Model):
    batch = models.ForeignKey(PatientBatch, on_delete=models.CASCADE, related_name='packs')
    start_date = models.DateField(null=True, blank=True)
    pack_number = models.PositiveSmallIntegerField(help_text="Pack sequence number (e.g., 1, 2, 3...)")
    # Unique barcode string printed on the physical Pack label
    barcode = models.CharField(max_length=64, unique=True, null=True, blank=True, db_index=True)
    is_packed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['batch', 'pack_number'], 
                name='unique_pack_per_batch'
            )
        ]

    def __str__(self):
        return f"Batch #{self.batch_id} - Pack {self.pack_number} ({self.barcode or 'No Barcode'})"
    

class BatchAttachment(models.Model):
    class Status(models.IntegerChoices):
        PENDING = 1, 'Pending'
        PROCESSING = 2, 'Processing'
        FAILURE = 3, 'Failure'
        SUCCESS = 4, 'Success'

    batch = models.ForeignKey(PatientBatch, on_delete=models.CASCADE, related_name='attachments')
    note = models.TextField(blank=True, null=True, help_text="Communication notes or observations")
    image_base64 = models.TextField(blank=True, null=True, help_text="Base64 encoded string if stored in database")
    celery_task_id = models.CharField(null=True, blank=True, max_length=255, unique=True)
    celery_status = models.SmallIntegerField(choices=Status.choices, default=Status.PENDING)
    is_pii_passed = models.BooleanField(default=False, help_text="Flag indicating AI passed PII check")
    error_message = models.CharField(null=True, blank=True, default='', max_length= 255)
    checked_at = models.DateTimeField(null=True, blank=True)

    # 紀錄上傳者與時間
    uploaded_by = models.ForeignKey(Staff, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Attachment #{self.id} for Batch #{self.batch_id}"