from rest_framework.viewsets import ModelViewSet

from models import *
from serializers import *


class UserVIewSet(ModelViewSet):
    queryset = User
    serializer_class = UserSerializer


class StaffVIewSet(ModelViewSet):
    queryset = Staff
    serializer_class = StaffSerializer


class PatientVIewSet(ModelViewSet):
    queryset = Patient
    serializer_class = PatientSerializer


class PatientBatchVIewSet(ModelViewSet):
    queryset = PatientBatch
    serializer_class = PatientBatchSerializer


class BatchHistoryVIewSet(ModelViewSet):
    queryset = BatchHistory
    serializer_class = BatchHistorySerializer


class PackVIewSet(ModelViewSet):
    queryset = Pack
    serializer_class = PackSerializer


class BatchAttachmentVIewSet(ModelViewSet):
    queryset = BatchAttachment
    serializer_class = BatchAttachmentSerializer