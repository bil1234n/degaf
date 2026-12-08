from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.db.models import Q


class PhoneOrEmailBackend(ModelBackend):
    """Authenticate with either the phone number or the email address."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        identifier = username or kwargs.get("phone") or kwargs.get("email")
        if not identifier or not password:
            return None
        User = get_user_model()
        identifier = identifier.strip()
        user = User.objects.filter(Q(phone=identifier) | Q(email__iexact=identifier)).first()
        if user and user.check_password(password) and self.user_can_authenticate(user):
            return user
        # Run the hasher anyway to reduce timing differences.
        User().set_password(password)
        return None
