from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from .models import Pharmacy, Staff, Patient, PatientBatch, Pack, BatchAttachment


# 1. 客製化 Pharmacy (Pharmacy) 的 Admin 顯示
@admin.register(Pharmacy)
class PharmacyUserAdmin(BaseUserAdmin):
    list_display = ('email', 'pharmacy_name', 'code', 'has_authorized', 'is_active')
    
    # 1. 修改編輯頁面的欄位分組
    fieldsets = BaseUserAdmin.fieldsets + (
        ('Pharmacy Info', {'fields': ('pharmacy_name', 'code', 'has_authorized')}),
    )

    # 2. 修改「新增頁面」的欄位（讓新增時就能填 code）
    add_fieldsets = BaseUserAdmin.add_fieldsets + (
        ('Pharmacy Info', {
            'classes': ('wide',),
            'fields': ('email', 'pharmacy_name', 'code'),
        }),
    )


# 2. 註冊 Staff
@admin.register(Staff)
class StaffAdmin(admin.ModelAdmin):
    list_display = ('staff_code', 'name', 'pharmacy', 'role', 'is_active')
    list_filter = ('role', 'is_active', 'pharmacy')
    search_fields = ('staff_code', 'name')


# 3. 註冊 Patient
@admin.register(Patient)
class PatientAdmin(admin.ModelAdmin):
    list_display = ('patient_code', 'pharmacy', 'has_pak_fee', 'is_active')
    list_filter = ('is_active', 'pharmacy')
    search_fields = ('patient_code',)


# 4. 註冊 PatientBatch (搭配 Inline 顯示 Pack)
class PackInline(admin.TabularInline):
    """ Allows viewing/editing Packs directly inside the PatientBatch page """
    model = Pack
    extra = 0  # 預設多給 1 行空白的 Pack 供填寫
    fields = ('pack_number', 'barcode', 'is_packed')


@admin.register(PatientBatch)
class PatientBatchAdmin(admin.ModelAdmin):
    list_display = ('id', 'patient', 'start_date', 'week_supply', 'status', 'payment_status', 'created_at')
    list_filter = ('status', 'payment_status', 'created_at')
    search_fields = ('patient__patient_code',)
    inlines = [PackInline]  # 這樣你在看 Batch 的時候，下面可以直接看到隸屬的 Packs！

    def _get_history_staff(self, request, obj=None):
        """ 輔助函式：取得可用於 Audit Log 的 Staff 實體 """
        staff = getattr(request, 'staff', None)
        if not staff and request.user.is_authenticated:
            if request.user.is_superuser:
                # 🌟 抓取或建立 staff_code='0' 的 System Superuser
                pharmacy_instance = obj.patient.pharmacy if (obj and hasattr(obj, 'patient') and obj.patient) else request.user
                staff, _ = Staff.objects.get_or_create(
                    staff_code="0",
                    defaults={
                        "pharmacy": pharmacy_instance,
                        "name": "System Superuser",
                        "role": Staff.Role.ADMIN,
                        "is_active": True,
                    }
                )
            else:
                staff = Staff.objects.filter(pharmacy=request.user, role=Staff.Role.ADMIN).first()
        return staff

    def save_model(self, request, obj, form, change):
        """ 處理 Admin 儲存操作 """
        staff = self._get_history_staff(request, obj)
        if staff:
            obj._history_user = staff
            obj.last_modified_by = staff
        super().save_model(request, obj, form, change)

    def delete_model(self, request, obj):
            """ 🌟 關鍵修復：處理 Admin 單筆刪除操作 """
            staff = self._get_history_staff(request, obj)
            if staff:
                obj._history_user = staff
            super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        """ 🌟 關鍵修復：處理 Admin 勾選批次刪除操作 """
        for obj in queryset:
            staff = self._get_history_staff(request, obj)
            if staff:
                obj._history_user = staff
            obj.delete()


# 5. 註冊 BatchAttachment
@admin.register(BatchAttachment)
class BatchAttachmentAdmin(admin.ModelAdmin):
    list_display = ('id', 'batch', 'uploaded_by', 'is_pii_passed', 'created_at')