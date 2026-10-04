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


class PatientBatchSerializer(serializers.ModelSerializer):

    class Meta:
        model = PatientBatch
        fields = '__all__'


class BatchHistorySerializer(serializers.ModelSerializer):

    class Meta:
        model = BatchHistory
        fields = '__all__'


class PackSerializer(serializers.ModelSerializer):

    class Meta:
        model = Pack
        fields = '__all__'
        

class BatchAttachmentSerializer(serializers.ModelSerializer):

    class Meta:
        model = BatchAttachment
        fields = '__all__'