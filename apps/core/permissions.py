from rest_framework import permissions


class IsCustomer(permissions.BasePermission):
    message = "Only customers can perform this action."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and request.user.is_customer)


class IsWorker(permissions.BasePermission):
    message = "Only workers can perform this action."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and request.user.is_worker)


class IsAgencyOwner(permissions.BasePermission):
    message = "Only agency or company owners can perform this action."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and request.user.is_agency)


class IsOwnerOrReadOnly(permissions.BasePermission):
    """Object-level permission: object must expose `user` or `owner`."""

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        owner = getattr(obj, "user", None) or getattr(obj, "owner", None)
        return owner == request.user or request.user.is_staff
