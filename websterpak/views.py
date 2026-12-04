import logging

from rest_framework.viewsets import ModelViewSet
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError as DRFValidationError

from django.core.cache import cache
from django.core.exceptions import ValidationError, PermissionDenied

from rest_framework import status
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from .services import (
    authenticate_staff_generate_token,
    create_celery_tasks,
    archive_batch_and_create_next,
    BATCH_ROLLOVER_STAFF_ROLES,
    issue_upload_token,
    valid_manage_request,
    valid_upload_request,
    verify_upload_token,
)
from .tasks import async_create_attachment_task

from .models import *
from .serializers import *

log = logging.getLogger(__name__)


class PharmacyVIewSet(ModelViewSet):
    # serializer 只輸出 Pharmacy 自己的欄位，staffs/patients 沒人讀，
    # 多加 prefetch 等於每個 request 多兩條查詢。
    queryset = Pharmacy.objects.all()
    serializer_class = PharmacySerializer
    permission_classes = [IsAuthenticated]


class StaffVIewSet(ModelViewSet):
    serializer_class = StaffSerializer
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    # 只有 staff_code_login 那個 action 掛了 ScopedRateThrottle，scope 由此指定
    throttle_scope = 'staff_login'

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

    @action(
        detail=False,
        methods=['post'],
        url_path='staff_code_login',
        throttle_classes=[ScopedRateThrottle],
    )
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

        except DRFValidationError as e:
            # 真正的失敗原因（代號不存在 / PIN 錯）只寫 server log，
            # 回瀏覽器的一律同一句，否則可以拿來列舉有效的員工代號。
            log.info('staff login rejected (pharmacy=%s): %s',
                     getattr(pharmacy, 'id', None), e.detail)
            return Response({"detail": "Staff code or PIN is incorrect."},
                            status=status.HTTP_400_BAD_REQUEST)

        except Exception:
            log.exception('staff login failed unexpectedly (pharmacy=%s)',
                          getattr(pharmacy, 'id', None))
            return Response({"detail": "An unexpected error occurred."},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class PatientVIewSet(ModelViewSet):
    # PatientSerializer 不會輸出 batches，prefetch 只是白掃一次全部 batch。
    queryset = Patient.objects.select_related('pharmacy').all()
    serializer_class = PatientSerializer
    permission_classes = [IsAuthenticated]


class PatientBatchVIewSet(ModelViewSet):
    
    serializer_class = PatientBatchSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        pharmacy = self.request.user

        # 序列化會用到 patient（含 patient.pharmacy）、checked_by、last_modified_by；
        # 沒 join 的話每一列都要再各打一次查詢（實測 112 列 = 112 條 pharmacy + 112 條 staff）。
        queryset = (
            PatientBatch.objects
            .filter(patient__pharmacy=pharmacy)
            .select_related('patient__pharmacy', 'checked_by', 'last_modified_by')
            .prefetch_related('packs', 'attachments')
        )

        # 新增 batch 的表單需要看到已封存的歷史 batch（上一個 batch 的 cycle_week /
        # 最後一包日期），否則前端無法驗證 start_date。預設行為不變：封存的一律隱藏。
        if self.request.query_params.get('include_archived') != '1':
            queryset = queryset.exclude(status=PatientBatch.Status.ARCHIVED)

        cycle_week = self.request.query_params.get('cycle_week')
        if cycle_week:
            queryset = queryset.filter(cycle_week=cycle_week)

        # 病人詳情只需要這個人的期別；沒這個 filter 的話前端是抓全部 batch
        # （含封存）再自己過濾，資料一多就是整份 100 KB 起跳。
        patient_id = self.request.query_params.get('patient')
        if patient_id:
            if not str(patient_id).isdigit():
                return queryset.none()
            queryset = queryset.filter(patient_id=patient_id)

        return queryset
    
    def get_serializer_context(self):
        context = super().get_serializer_context()
        # 只有明示 ?with_history=1 才回傳歷史（前端目前沒用到）。
        context['include_history'] = self.request.query_params.get('with_history') == '1'
        return context

    def perform_create(self, serializer):
        serializer.save()

    def perform_update(self, serializer):
        serializer.save()

    def perform_destroy(self, instance):
        instance.delete()

    @action(detail=True, methods=['post'], url_path='rollover')
    def rollover(self, request, pk=None):
        """Archive a collected batch and create its next-cycle TODO batch."""
        staff = getattr(request, 'staff', None)
        if staff is None or staff.role not in BATCH_ROLLOVER_STAFF_ROLES:
            return Response(
                {"detail": "Only managers and admins can archive a batch."},
                status=status.HTTP_403_FORBIDDEN,
            )

        # 多租戶隔離：只能操作自己藥局的 batch
        batch = PatientBatch.objects.filter(
            pk=pk, patient__pharmacy=request.user
        ).first()
        if batch is None:
            return Response(
                {"detail": "Batch not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            archived, new_batch = archive_batch_and_create_next(batch.id, staff=staff)
        except DRFValidationError as e:
            detail = e.detail
            if isinstance(detail, dict):
                detail = next(iter(detail.values()))
            if isinstance(detail, list):
                detail = detail[0]
            return Response(
                {"detail": str(detail)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "success": True,
                "archived_batch": PatientBatchSerializer(archived, context={'request': request}).data,
                "new_batch": PatientBatchSerializer(new_batch, context={'request': request}).data,
            },
            status=status.HTTP_200_OK,
        )


# class PackVIewSet(ModelViewSet):
#     queryset = Pack.objects.select_related('batch').all()
#     serializer_class = PackSerializer
#     permission_classes = [IsAuthenticated]


class BatchAttachmentVIewSet(ModelViewSet):
    serializer_class = BatchAttachmentSerializer
    permission_classes = [IsAuthenticated]
    throttle_scope = None

    def get_queryset(self):
        user = self.request.user
        if not user.is_authenticated:
            return BatchAttachment.objects.none()

        qs = BatchAttachment.objects.select_related('batch__patient')

        # is_superuser 才全看；is_staff 是 Django admin 旗標，不是租戶旗標
        if not user.is_superuser:
            qs = qs.filter(batch__patient__pharmacy=user)

        batch_id = self.request.query_params.get('batch')
        if batch_id:
            qs = qs.filter(batch_id=batch_id)
        return qs.order_by('-created_at')

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        pharmacy, staff = valid_upload_request(request, serializer.validated_data)
        task_id = create_celery_tasks(pharmacy, staff, serializer.validated_data)

        return Response({
            "status": "accepted",
            "task_id": task_id,
            "message": "Payload received. Processing creation and AI audit in the background."
        }, status=status.HTTP_202_ACCEPTED)

    @action(detail=False, methods=['post'], url_path='upload_token')
    def upload_token(self, request):
        """電腦端（已登入）換取 QR 用的短效 token。"""
        pharmacy, staff = valid_manage_request(request)
        if staff is None:
            raise PermissionDenied("A staff token is required to create an upload link.")

        batch = PatientBatch.objects.filter(
            id=request.data.get('batch'),
            patient__pharmacy=pharmacy,
        ).first()
        if batch is None:
            raise PermissionDenied("Batch not found in your pharmacy.")

        return Response(issue_upload_token(pharmacy, staff, batch))

    @action(
        detail=False,
        methods=['post'],
        url_path='public_upload',
        permission_classes=[AllowAny],
        authentication_classes=[],
        throttle_classes=[ScopedRateThrottle],
        throttle_scope='public_upload',
    )
    def public_upload(self, request):
        """手機掃 QR：只信簽章 token；staff 由 token 反查，永不為 None。"""
        serializer = PublicUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        batch, pharmacy, staff = verify_upload_token(
            serializer.validated_data['token'],
            serializer.validated_data['batch'],
        )

        task_id = create_celery_tasks(
            pharmacy,
            staff,
            {
                'batch': batch,
                'image_base64': serializer.validated_data['image_base64'],
            },
        )

        return Response({
            "status": "accepted",
            "task_id": task_id,
            "message": "Photo received. PII check is running in the background."
        }, status=status.HTTP_202_ACCEPTED)