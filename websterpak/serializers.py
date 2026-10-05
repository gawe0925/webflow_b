from rest_framework import serializers
from models import *


class UserSerializer(serializers.ModelSerializer):

    class Meta:
        model = User
        fields = '__all__'
        read_only_fields = ['id', 'is_superuser']


class StaffSerializer(serializers.ModelSerializer):

    class Meta:
        model = Staff
        fields = '__all__'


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


class PatientBatchSerializer(serializers.ModelSerializer):
    recent_histories = serializers.SerializerMethodField()

    class Meta:
        model = PatientBatch
        fields = '__all__'

    def get_recent_histories(self, obj):
        histories = obj.history.all()[:3]
        return HistoricalBatchSerializer(histories, many=True).data


class PackSerializer(serializers.ModelSerializer):

    class Meta:
        model = Pack
        fields = '__all__'
        

class BatchAttachmentSerializer(serializers.ModelSerializer):

    class Meta:
        model = BatchAttachment
        fields = '__all__'