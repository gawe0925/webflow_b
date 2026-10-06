from rest_framework import permissions
from rest_framework.permissions import BasePermission, SAFE_METHODS


class IsPharmacy(BasePermission):

    def has_permission(self, request, view, obj):
        return request.pharmacy.is_authenticated and request.pharmacy == obj.patient.pharmacy


class IsAdmin(BasePermission):

    def has_permission(self, request, view):
        return bool(request.staff and request.staff.is_admin)
    

class IsPharmacist(BasePermission):

    def has_permission(self, request, view):
        return bool(request.staff and request.staff.is_pharmacist)
    

class IsManager(BasePermission):

    def has_permission(self, request, view):
        return bool(request.staff and request.staff.is_manager)