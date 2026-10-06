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
        requested_user = self.context.get('request').staff
        pin_code = validated_data.pop('pin_code', None)
        log.debug("call services.validate_deactivation")
        services.validate_deactivation(instance, requested_user, validated_data)
        services.validate_role_update(instance, requested_user, validated_data)

        return services.update_staff(instance, validated_data, pin_code)


class PatientSerializer(serializers.ModelSerializer):

    class Meta:
        model = Patient
        fields = '__all__'


class HistoricalBatchSerializer(serializers.ModelSerializer):
    modified_by = serializers.SerializerMethodField()
    status_display = serializers.CharField(source='get_status_display')

    class Meta:
        # 指向套件自動生成的 Historical Model
        model = PatientBatch.history.model
        fields = ['history_date', 'modified_by', 'status_display', 'history_change_reason']

    def get_modified_by(self, obj):
        return obj.history_user.name if obj.history_user else "System"


class PatientBatchSerializer(serializers.ModelSerializer):
    recent_histories = serializers.SerializerMethodField()

    class Meta:
        model = PatientBatch
        fields = '__all__'

    def get_recent_histories(self, obj):
        return HistoricalBatchSerializer(services.recent_histories(obj), many=True).data


class PackSerializer(serializers.ModelSerializer):

    class Meta:
        model = Pack
        fields = '__all__'
        

class BatchAttachmentSerializer(serializers.ModelSerializer):

    class Meta:
        model = BatchAttachment
        fields = '__all__'