from rest_framework.viewsets import ModelViewSet
from rest_framework.permissions import IsAuthenticated

from models import *
from serializers import *


class UserVIewSet(ModelViewSet):
    queryset = User
    serializer_class = UserSerializer
    permission_classes = [IsAuthenticated]


class StaffVIewSet(ModelViewSet):
    queryset = Staff
    serializer_class = StaffSerializer
    permission_classes = [IsAuthenticated]


class PatientVIewSet(ModelViewSet):
    queryset = Patient
    serializer_class = PatientSerializer
    permission_classes = [IsAuthenticated]


class PatientBatchVIewSet(ModelViewSet):
    queryset = PatientBatch
    serializer_class = PatientBatchSerializer
    permission_classes = [IsAuthenticated]


class BatchHistoryVIewSet(ModelViewSet):
    queryset = BatchHistory
    serializer_class = BatchHistorySerializer
    permission_classes = [IsAuthenticated]


class PackVIewSet(ModelViewSet):
    queryset = Pack
    serializer_class = PackSerializer
    permission_classes = [IsAuthenticated]


class BatchAttachmentVIewSet(ModelViewSet):
    queryset = BatchAttachment
    serializer_class = BatchAttachmentSerializer
    permission_classes = [IsAuthenticated]