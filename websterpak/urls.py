from django.urls import path
from .views import StaffVIewSet
from django.urls import path, include
from rest_framework.routers import DefaultRouter

router = DefaultRouter()    
router.register(r'', StaffVIewSet, basename='staff')

urlpatterns = [
    path('', include(router.urls)),
]