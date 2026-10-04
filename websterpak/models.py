from django.db import models
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.hashers import make_password, check_password


class User(AbstractUser):
    email = models.EmailField(max_length=50, unique=True)
    pharmacy_name = models.CharField(max_length=100)
    code = models.CharField(max_length=10, unique=True)
    has_authorised = models.BooleanField(default=False)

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

    pharmacy = models.ForeignKey(User, on_delete=models.CASCADE, related_name='staffs')
    name = models.CharField(max_length=50)
    staff_code = models.CharField(max_length=10)
    # second login page password
    pin_code = models.CharField(max_length=128)
    
    # 資料庫存整數 SmallInteger
    role = models.SmallIntegerField(choices=Role.choices, default=Role.ASSISTANT)
    is_active = models.BooleanField(default=True)
    # only manager can manage staffs
    is_manager = models.BooleanField(default=False)
    # the right to see dispensary kanban
    can_view_all = models.BooleanField(default=False)

    class Meta:
        unique_together = ('pharmacy', 'staff_code')

    def __str__(self):
        return f"[{self.staff_code}] {self.name} - {self.pharmacy.name}"

    # Helper Methods: PIN 碼加密與驗證
    def set_pin(self, raw_pin):
        self.pin_code = make_password(raw_pin)

    def check_pin(self, raw_pin):
        return check_password(raw_pin, self.pin_code)


class Patient(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='patients')
    patient_code = models.CharField(max_length=10)
    has_pak_fee = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ('user', 'patient_code')

    def __str__(self):
        return f"{self.patient_code} ({self.User.code})"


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

    # IntegerChoices for payment status
    class PaymentStatus(models.IntegerChoices):
        UNPAID = 1, 'Unpaid'
        PAID = 2, 'Paid'

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name='batches')
    week_supply = models.IntegerField(default=1)
    notes = models.TextField(max_length=500)
    start_date = models.DateField(null=True, blank=True)
    status = models.SmallIntegerField(choices=Status.choices, default=Status.TODO)
    payment_status = models.SmallIntegerField(choices=PaymentStatus.choices, default=PaymentStatus.UNPAID)
    
    # Tracking responsibility (null=True, on_delete=models.SET_NULL prevents losing logs if staff is deleted)
    last_modified_by = models.ForeignKey(Staff, on_delete=models.SET_NULL, null=True, blank=True)

    # Audit timestamps
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Batch #{self.id} | Patient: {self.patient.patient_code} | Status: {self.get_status_display()}"


class BatchHistory(models.Model):
    batch = models.ForeignKey(PatientBatch, on_delete=models.CASCADE, related_name='histories')
    pre_status = models.SmallIntegerField(choices=PatientBatch.Status.choices)
    new_status = models.SmallIntegerField(choices=PatientBatch.Status.choices)

    pre_payment_status = models.SmallIntegerField(choices=PatientBatch.PaymentStatus.choices)
    new_payment_status = models.SmallIntegerField(choices=PatientBatch.PaymentStatus.choices)

    # Tracking responsibility (null=True, on_delete=models.SET_NULL prevents losing logs if staff is deleted)
    last_modified_by = models.ForeignKey(Staff, on_delete=models.SET_NULL, null=True, blank=True)

    # Audit timestamps
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Batch #{self.batch_id} | Status: {self.get_pre_status_display()} -> {self.get_new_status_display()}"


class Pack(models.Model):
    batch = models.ForeignKey(PatientBatch, on_delete=models.CASCADE, related_name='packs')
    # Unique barcode string printed on the physical Pack label
    barcode = models.CharField(max_length=64, unique=True, null=True, blank=True, db_index=True)
    is_packed = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.barcode}"
    

class BatchAttachment(models.Model):
    batch = models.ForeignKey(PatientBatch, on_delete=models.CASCADE, related_name='attachments')

    note = models.TextField(blank=True, null=True, help_text="Communication notes or observations")
    # Firestore Base64 string fallback if storing as string
    image_base64 = models.TextField(blank=True, null=True, help_text="Base64 encoded string if stored in database")
    image = models.ImageField(upload_to='batch_attachments/%Y/%m/', null=True, blank=True)

    is_pii_passed = models.BooleanField(default=False, help_text="Flag indicating AI passed PII check")

    # 紀錄上傳者與時間
    uploaded_by = models.ForeignKey(Staff, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Attachment #{self.id} for Batch #{self.batch_id}"