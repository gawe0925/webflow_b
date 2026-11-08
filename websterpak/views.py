from rest_framework.viewsets import ModelViewSet
from rest_framework.permissions import IsAuthenticated
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework.decorators import action
from django.core.exceptions import ValidationError

from rest_framework import status
from rest_framework.response import Response
from .tasks import async_create_attachment_task
from .services import valid_upload_request, authenticate_staff_generate_token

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

    @action(detail=False, methods=['post'], url_path='staff_code_login')
    def staff_code_login(self, request):
        staff_code = request.data.get('staff_code')
        pin = request.data.get('pin')
        
        # Retrieve pharmacy from request (injected by JWT or middleware)
        pharmacy = getattr(request, 'pharmacy', None)
        if not pharmacy and hasattr(request.user, 'is_authenticated') and request.user.is_authenticated:
            pharmacy = request.user

        try:
            # Delegate all business/auth logic to services.py
            staff, staff_token = authenticate_staff_generate_token(pharmacy, staff_code, pin)
            
            return Response({
                "success": True,
                "staff": {
                    "id": staff.id,
                    "staffCode": staff.staff_code,
                    "name": staff.name,
                    "role": staff.role,
                },
                "staff_token": staff_token
            }, status=status.HTTP_200_OK)

        except ValidationError as e:
            return Response({"detail": e.messages[0] if hasattr(e, 'messages') else str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({"detail": "An unexpected error occurred."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class PatientVIewSet(ModelViewSet):
    queryset = Patient.objects.all()
    serializer_class = PatientSerializer
    permission_classes = [IsAuthenticated]


class PatientBatchVIewSet(ModelViewSet):
    queryset = PatientBatch.objects.all()
    serializer_class = PatientBatchSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        queryset = super().get_queryset()
        cycle_week = self.request.query_params.get('cycle_week')
        if cycle_week:
            queryset = queryset.filter(cycle_week=cycle_week)
        return queryset


class PackVIewSet(ModelViewSet):
    queryset = Pack.objects.all()
    serializer_class = PackSerializer
    permission_classes = [IsAuthenticated]


class BatchAttachmentVIewSet(ModelViewSet):
    queryset = BatchAttachment.objects.all()
    serializer_class = BatchAttachmentSerializer
    permission_classes = [IsAuthenticated]

    def create(self, request, *args, **kwargs):
        # 1. 透過 Serializer 做基礎的欄位格式驗證 (確保資料結構沒壞)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        pharmacy, staff = valid_upload_request(request, serializer.validated_data)
        
        # batch instance
        batch = serializer.validated_data.pop('batch')
        attachment = BatchAttachment.objects.create(
            batch=batch,
            uploaded_by=staff,
            celery_status=BatchAttachment.Status.PENDING
        )

        task = async_create_attachment_task.delay(
            validated_data=serializer.validated_data,
            pharmacy_id=pharmacy.id,
            staff_id=staff.id,
            attachment_id=attachment.id
        )

        if hasattr(attachment, '_history_user'):
            attachment._history_user = staff

        attachment.celery_task_id = task.id
        attachment.save()
        
        # 4. 瞬間秒速回傳 202 Accepted 與 task_id 給前端，保持系統超高效能
        return Response({
            "status": "accepted",
            "task_id": task.id,
            "message": "Payload received. Processing creation and AI audit in the background."
        }, status=status.HTTP_202_ACCEPTED)