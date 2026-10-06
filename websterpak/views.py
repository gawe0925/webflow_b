from rest_framework.viewsets import ModelViewSet
from rest_framework.permissions import IsAuthenticated
from rest_framework_simplejwt.authentication import JWTAuthentication

from .models import *
from .serializers import *


class PharmacyVIewSet(ModelViewSet):
    queryset = Pharmacy.objects.all()
    serializer_class = PharmacySerializer
    permission_classes = [IsAuthenticated]


class StaffVIewSet(ModelViewSet):
    queryset = Staff.objects.all()
    serializer_class = StaffSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]


class PatientVIewSet(ModelViewSet):
    queryset = Patient.objects.all()
    serializer_class = PatientSerializer
    permission_classes = [IsAuthenticated]


class PatientBatchVIewSet(ModelViewSet):
    queryset = PatientBatch.objects.all()
    serializer_class = PatientBatchSerializer
    permission_classes = [IsAuthenticated]


class PackVIewSet(ModelViewSet):
    queryset = Pack.objects.all()
    serializer_class = PackSerializer
    permission_classes = [IsAuthenticated]


class BatchAttachmentVIewSet(ModelViewSet):
    queryset = BatchAttachment.objects.all()
    serializer_class = BatchAttachmentSerializer
    permission_classes = [IsAuthenticated]