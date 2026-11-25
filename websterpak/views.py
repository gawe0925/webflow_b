from rest_framework.viewsets import ModelViewSet
from rest_framework.permissions import IsAuthenticated
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework.decorators import action

from django.core.cache import cache
from django.core.exceptions import ValidationError

from rest_framework import status
from rest_framework.response import Response
from .services import authenticate_staff_generate_token, create_celery_tasks

from .models import *
from .serializers import *


class PharmacyVIewSet(ModelViewSet):
    queryset = Pharmacy.objects.prefetch_related('staffs', 'patients').all()
    serializer_class = PharmacySerializer
    permission_classes = [IsAuthenticated]


class StaffVIewSet(ModelViewSet):
    serializer_class = StaffSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        return super().create(request, *args, **kwargs)

    def get_queryset(self):
        # 1. 取得當前透過 JWT 登入的藥局 (Pharmacy)
        user = self.request.user
        
        # 2. 嚴格過濾：只回傳該藥局底下的員工清單
        if hasattr(user, 'pharmacy_name'): # 代表是 Pharmacy 實例
            return Staff.objects.filter(pharmacy=user).select_related('pharmacy')
        
        # 如果是其他身分，預設防禦性回傳空或依需求調整
        return Staff.objects.none()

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
    queryset = Patient.objects.select_related('pharmacy').prefetch_related('batches').all()
    serializer_class = PatientSerializer
    permission_classes = [IsAuthenticated]


class PatientBatchVIewSet(ModelViewSet):
    
    serializer_class = PatientBatchSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        pharmacy = self.request.user

        cache_key = f"pharmacy_{pharmacy.id}_batches"

        queryset = cache.get(cache_key)

        if queryset is None:
            queryset = PatientBatch.objects.filter(patient__pharmacy=pharmacy).select_related(
                    'patient', 'checked_by'
                ).prefetch_related(
                    'packs', 'attachments'
                )
            
            cache.set(cache_key, queryset, timeout=60)

        cycle_week = self.request.query_params.get('cycle_week')
        if cycle_week:
            queryset = [b for b in queryset if str(b.cycle_week) == str(cycle_week)]
        return queryset
    
    def perform_create(self, serializer):
        serializer.save()
        cache.delete(f"pharmacy_{self.request.user.id}_batches")

    def perform_update(self, serializer):
        serializer.save()
        cache.delete(f"pharmacy_{self.request.user.id}_batches")

    def perform_destroy(self, instance):
        pharmacy_id = instance.patient.pharmacy.id
        instance.delete()
        cache.delete(f"pharmacy_{pharmacy_id}_batches")


# class PackVIewSet(ModelViewSet):
#     queryset = Pack.objects.select_related('batch').all()
#     serializer_class = PackSerializer
#     permission_classes = [IsAuthenticated]


class BatchAttachmentVIewSet(ModelViewSet):
    queryset = BatchAttachment.objects.all()
    serializer_class = BatchAttachmentSerializer
    permission_classes = [IsAuthenticated]

    def create(self, request, *args, **kwargs):
        # 1. 透過 Serializer 做基礎的欄位格式驗證 (確保資料結構沒壞)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        task_id = create_celery_tasks(request, serializer.validated_data)
        print('task_id:', task_id)
        # 4. 瞬間秒速回傳 202 Accepted 與 task_id 給前端，保持系統超高效能
        return Response({
            "status": "accepted",
            "task_id": task_id,
            "message": "Payload received. Processing creation and AI audit in the background."
        }, status=status.HTTP_202_ACCEPTED)