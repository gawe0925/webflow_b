from rest_framework import serializers
from .models import *
from . import services
import logging
from rest_framework.validators import UniqueTogetherValidator

log = logging.getLogger(__name__)


class PharmacySerializer(serializers.ModelSerializer):

    class Meta:
        model = Pharmacy
        fields = '__all__'
        read_only_fields = ['id', 'is_superuser']

    def create(self, validated_data):
        request = self.context['request']
        return services.create_pharmacy(validated_data, request)
    
    def update(self, instance, validated_data):
        request = self.context['request']
        return services.update_pharmacy(instance, validated_data, request)


class StaffSerializer(serializers.ModelSerializer):
    pharmacy = serializers.ReadOnlyField(source='pharmacy.username')
    pin_code = serializers.CharField(write_only=True)

    class Meta:
        model = Staff
        fields = '__all__'
        read_only_fields = ['id']

    def create(self, validated_data):
        request = self.context['request']
        return services.create_staff(validated_data, request)

    def update(self, instance, validated_data):
        request = self.context.get('request', None)
        pin_code = validated_data.pop('pin_code', None)
        log.debug("validate_update begin")
        services.validate_staff_update(instance, request, validated_data)

        return services.update_staff(instance, validated_data, pin_code)


class PatientSerializer(serializers.ModelSerializer):
    pharmacy = serializers.ReadOnlyField(source='pharmacy.username')

    class Meta:
        model = Patient
        fields = '__all__'

    def create(self, validated_data):
        request = self.context['request']
        return services.create_patient(validated_data, request)
    
    def update(self, instance, validated_data):
        request = self.context['request']
        return services.update_patient(instance, validated_data, request)
    

class PackSerializer(serializers.ModelSerializer):

    class Meta:
        model = Pack
        fields = '__all__'

    def create(self, validated_data):
        request = self.context['request']
        return services.create_pack(validated_data, request)

    def update(self, instance, validated_data):
        request = self.context['request']
        return services.create_pack(instance, validated_data, request)

    def delete(self, instance):
        request = self.context['request']
        return services.delete_pack_and_reorder(instance, request)
        

class HistoricalBatchSerializer(serializers.ModelSerializer):
    modified_by = serializers.SerializerMethodField()
    status_display = serializers.CharField(source='get_status_display')
    last_modified_by_name = serializers.ReadOnlyField(source='last_modified_by.name')

    class Meta:
        # 指向套件自動生成的 Historical Model
        model = PatientBatch.history.model
        fields = ['history_date', 'modified_by', 'last_modified_by_name', 'status_display', 'history_change_reason']

    def get_modified_by(self, obj):
        return obj.history_user.name if obj.history_user else "System"


class PatientBatchSerializer(serializers.ModelSerializer):
    """
    Serializer for PatientBatch entities.
    
    Includes nested serializers (`patient_info` and `packs`) for GET responses
    to supply the frontend Kanban board with full context in a single query,
    eliminating N+1 API requests for patient details and pack progress.
    """
    recent_histories = serializers.SerializerMethodField()
    patient = serializers.PrimaryKeyRelatedField(queryset=Patient.objects.all())
    checked_by = serializers.PrimaryKeyRelatedField(
        queryset=Staff.objects.filter(role=Staff.Role.PHARMACIST), 
        required=False, allow_null=True
    )

    checked_by_name = serializers.SerializerMethodField()
    last_modified_by_name = serializers.SerializerMethodField()
    patient_info = PatientSerializer(source='patient', read_only=True)
    packs = PackSerializer(many=True, read_only=True)

    class Meta:
        model = PatientBatch
        fields = [
            'id',
            'patient', 
            'patient_info',
            'week_supply', 
            'notes', 
            'start_date', 
            'status', 
            'payment_status',
            'last_modified_by',
            'last_modified_by_name',
            'checked_by',
            'checked_by_name',
            'checked_at',
            'updated_at', 
            'created_at', 
            'recent_histories', 
            'packs'
        ]

    def get_recent_histories(self, obj):
        return HistoricalBatchSerializer(services.recent_histories(obj), many=True).data
    
    def get_last_modified_by_name(self, obj):
        if obj.last_modified_by:
            return obj.last_modified_by.name
        return None
    
    def get_checked_by_name(self, obj):
        if obj.checked_by:
            return obj.checked_by.name
        return None
    
    def create(self, validated_data):
        request = self.context['request']
        return services.create_patient_batch(validated_data, request)
    
    def update(self, instance, validated_data):
        request = self.context['request']
        return services.update_patient_batch(instance, validated_data, request)


class BatchAttachmentSerializer(serializers.ModelSerializer):
    # this will generate PatientBatch instance
    batch = serializers.PrimaryKeyRelatedField(queryset=PatientBatch.objects.all())
    
    # this will only take PatientBatch's id as primary_key
    # batch = serializers.IntegerField(write_only=True)

    class Meta:
        model = BatchAttachment
        fields = [
            'id', 'batch', 'note', 'image_base64', 'image', 
            'is_pii_passed', 'uploaded_by', 'created_at'
        ]
        read_only_fields = ['id', 'is_pii_passed', 'uploaded_by', 'created_at']

    def create(self, validated_data):
        return services.create_batch_attachment(validated_data, self.context['request'])