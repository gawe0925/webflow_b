from rest_framework import permissions
from rest_framework.permissions import BasePermission, SAFE_METHODS


class IsPharmacy(BasePermission):

    def has_permission(self, request, view, obj):
        return request.user.is_authenticated and request.user == obj.patient.user


class IsAdmin(BasePermission):

    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.is_admin
    

class IsPharmacist(BasePermission):

    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.is_pharmacist
    

class IsManager(BasePermission):

    def has_permission(self, request, view):
        return request.user.is_authenticated and request.user.is_manager