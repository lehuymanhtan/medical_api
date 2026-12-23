"""
Custom permission classes for RBAC (Role-Based Access Control)
"""
from rest_framework import permissions
from mainAPI.models import User, Appointment


class IsStudent(permissions.BasePermission):
    """
    Permission for student-only endpoints
    Superusers have full access
    """
    def has_permission(self, request, view):
        if request.user.is_authenticated and request.user.is_superuser:
            return True
        return request.user.is_authenticated and request.user.role == User.Role.STUDENT


class IsDoctor(permissions.BasePermission):
    """
    Permission for doctor-only endpoints
    Superusers have full access
    """
    def has_permission(self, request, view):
        if request.user.is_authenticated and request.user.is_superuser:
            return True
        return request.user.is_authenticated and request.user.role in [User.Role.DOCTOR, User.Role.ADMIN]


class IsAdmin(permissions.BasePermission):
    """
    Permission for admin-only endpoints
    Superusers have full access
    """
    def has_permission(self, request, view):
        if request.user.is_authenticated and request.user.is_superuser:
            return True
        return request.user.is_authenticated and request.user.role == User.Role.ADMIN


class IsOwnerOrDoctor(permissions.BasePermission):
    """
    Permission for accessing patient data
    - Superusers can access any data
    - Patients can only access their own data
    - Doctors and admins can access any patient data
    """
    def has_object_permission(self, request, view, obj):
        # Superusers can access everything
        if request.user.is_superuser:
            return True
        
        # Doctors and admins can access
        if request.user.role in [User.Role.DOCTOR, User.Role.ADMIN]:
            return True
        
        # Students can only access their own data
        if hasattr(obj, 'patient'):
            return obj.patient == request.user
        
        # For user profile objects
        if hasattr(obj, 'user'):
            return obj.user == request.user
        
        return obj == request.user


class CanCancelOwnAppointment(permissions.BasePermission):
    """
    Permission for canceling appointments
    - Superusers have full access
    - Students can cancel their own pending appointments
    - Doctors/admins can update any appointment
    """
    def has_permission(self, request, view):
        return request.user.is_authenticated

    def has_object_permission(self, request, view, obj):
        # Superusers have full access
        if request.user.is_superuser:
            return True
        
        # Doctors and admins have full access
        if request.user.role in [User.Role.DOCTOR, User.Role.ADMIN]:
            return True
        
        # Students can only cancel their own pending appointments
        if request.user.role == User.Role.STUDENT:
            return obj.patient == request.user and obj.status == Appointment.Status.PENDING
        
        return False


class IsDoctorOrOwnerReadOnly(permissions.BasePermission):
    """
    Permission for examination access
    - Superusers have full access
    - Doctors/admins have full access to all examinations
    - Students can only view their own examinations (read-only)
    """
    def has_permission(self, request, view):
        # All authenticated users can access
        return request.user.is_authenticated
    
    def has_object_permission(self, request, view, obj):
        # Superusers have full access
        if request.user.is_superuser:
            return True
        
        # Doctors and admins have full access
        if request.user.role in [User.Role.DOCTOR, User.Role.ADMIN]:
            return True
        
        # Students can only view their own data
        if request.user.role == User.Role.STUDENT:
            # Only allow safe methods (GET, HEAD, OPTIONS)
            if request.method in permissions.SAFE_METHODS:
                if hasattr(obj, 'patient'):
                    return obj.patient == request.user
                elif hasattr(obj, 'examination'):
                    return obj.examination.patient == request.user
            return False
        
        return False
