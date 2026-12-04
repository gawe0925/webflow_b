from django.urls import path
from .views import *
from django.urls import path, include
from rest_framework.routers import DefaultRouter

router = DefaultRouter(trailing_slash=False)
router.register(r'pharmacy', PharmacyVIewSet, basename='pharmacy')
router.register(r'staff', StaffVIewSet, basename='staff')
router.register(r'patients', PatientVIewSet, basename='patients')
router.register(r'batches', PatientBatchVIewSet, basename='batches')
# router.register(r'packs', PackVIewSet, basename='packs')
router.register(r'attach', BatchAttachmentVIewSet, basename='attach')

urlpatterns = [
    path('', include(router.urls)),
]