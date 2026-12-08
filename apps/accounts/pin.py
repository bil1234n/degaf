"""Phone + 6-digit PIN sign-in used by the mobile app.

Flow
  1. POST /auth/phone/check/   {phone}                 -> does an account exist? (first name only)
  2. POST /auth/pin/login/     {phone, pin}            -> tokens   (5 wrong PINs = locked 15 min)
     POST /auth/pin/register/  {phone, pin, name, role} -> tokens
  3. POST /auth/pin/forgot/    {phone}                 -> SMS a 6-digit code (10 min)
     POST /auth/pin/reset/     {phone, code, pin}      -> new PIN + tokens

Errors carry a machine-readable `code` so the app can show them in the user's language.
The PIN is stored like a password (salted hash via set_password). Staff keep their
password for the web console.
"""
import logging
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, serializers, status
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from .models import PinResetCode, User
from .serializers import UserSerializer, tokens_for

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
LOCK_MINUTES = 15
CODE_MINUTES = 10
WEAK_PINS = {"000000", "111111", "222222", "333333", "444444", "555555", "666666", "777777", "888888",
             "999999", "123456", "654321", "123123", "112233", "121212"}


def normalize_phone(raw):
    """Accept 0911223344, 911223344, 251911223344 or +251911223344. Return +2519XXXXXXXX or None."""
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith("251"):
        digits = digits[3:]
    if digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 9 and digits[0] in "79":
        return "+251" + digits
    return None


def error(code, message, http=status.HTTP_400_BAD_REQUEST, **extra):
    return Response({"detail": message, "code": code, **extra}, status=http)


def auth_payload(user, request):
    return {"user": UserSerializer(user, context={"request": request}).data, "tokens": tokens_for(user)}


def send_sms(phone, text):
    """Hook for an SMS gateway. Until one is configured, the message is written to the server log."""
    logger.warning("SMS to %s: %s", phone, text)
    print(f"[SMS] to {phone}: {text}", flush=True)  # visible in the runserver window


class PhoneSerializer(serializers.Serializer):
    phone = serializers.CharField()


class PinLoginSerializer(PhoneSerializer):
    pin = serializers.CharField()


class PinRegisterSerializer(PhoneSerializer):
    pin = serializers.CharField()
    first_name = serializers.CharField(max_length=80)
    last_name = serializers.CharField(max_length=80, required=False, allow_blank=True)
    role = serializers.ChoiceField(choices=[User.Role.CUSTOMER, User.Role.WORKER, User.Role.AGENCY],
                                   default=User.Role.CUSTOMER)
    language = serializers.ChoiceField(choices=User.Language.choices, default=User.Language.AMHARIC)
    agency_name = serializers.CharField(required=False, allow_blank=True)


class PinResetSerializer(PhoneSerializer):
    code = serializers.CharField()
    pin = serializers.CharField()


def pin_problem(pin):
    if not re.fullmatch(r"\d{6}", pin or ""):
        return error("pin_format", "The PIN must be exactly 6 digits.")
    if pin in WEAK_PINS:
        return error("pin_weak", "This PIN is too easy to guess. Choose another one.")
    return None


class _Base(APIView):
    permission_classes = (permissions.AllowAny,)
    authentication_classes = ()
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "pin"


class PhoneCheckView(_Base):
    @extend_schema(request=PhoneSerializer, responses={200: None})
    def post(self, request):
        phone = normalize_phone(request.data.get("phone"))
        if not phone:
            return error("phone_invalid", "Enter a valid Ethiopian phone number, e.g. 911 22 33 44.")
        user = User.objects.filter(phone=phone, is_active=True).first()
        return Response({"phone": phone, "exists": bool(user), "first_name": user.first_name if user else ""})


class PinLoginView(_Base):
    @extend_schema(request=PinLoginSerializer, responses={200: None})
    def post(self, request):
        phone = normalize_phone(request.data.get("phone"))
        pin = str(request.data.get("pin") or "")
        if not phone:
            return error("phone_invalid", "Enter a valid phone number.")
        with transaction.atomic():
            user = User.objects.select_for_update().filter(phone=phone).first()
            if not user or not user.is_active:
                return error("not_found", "No account uses this phone number.", status.HTTP_404_NOT_FOUND)
            now = timezone.now()
            if user.pin_locked_until and user.pin_locked_until > now:
                minutes = max(1, int((user.pin_locked_until - now).total_seconds() // 60) + 1)
                return error("locked", f"Too many wrong PINs. Try again in {minutes} minutes or reset your PIN.",
                             status.HTTP_423_LOCKED, minutes=minutes)
            if not user.check_password(pin):
                user.pin_failed_attempts += 1
                left = MAX_ATTEMPTS - user.pin_failed_attempts
                if left <= 0:
                    user.pin_failed_attempts = 0
                    user.pin_locked_until = now + timedelta(minutes=LOCK_MINUTES)
                    user.save(update_fields=["pin_failed_attempts", "pin_locked_until"])
                    return error("locked", f"Too many wrong PINs. Try again in {LOCK_MINUTES} minutes or reset your PIN.",
                                 status.HTTP_423_LOCKED, minutes=LOCK_MINUTES)
                user.save(update_fields=["pin_failed_attempts"])
                return error("wrong_pin", "Incorrect PIN.", attempts_left=left)
            user.pin_failed_attempts = 0
            user.pin_locked_until = None
            user.last_login = now
            user.save(update_fields=["pin_failed_attempts", "pin_locked_until", "last_login"])
        return Response(auth_payload(user, request))


class PinRegisterView(_Base):
    @extend_schema(request=PinRegisterSerializer, responses={201: None})
    def post(self, request):
        data = PinRegisterSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        phone = normalize_phone(v["phone"])
        if not phone:
            return error("phone_invalid", "Enter a valid phone number.")
        if problem := pin_problem(v["pin"]):
            return problem
        if User.objects.filter(phone=phone).exists():
            return error("phone_taken", "An account with this phone number already exists.")
        if v["role"] == User.Role.AGENCY and not v.get("agency_name", "").strip():
            return error("agency_name", "Enter your agency or company name.")
        from apps.agencies.models import Agency
        from apps.workers.models import WorkerProfile

        with transaction.atomic():
            user = User.objects.create_user(phone=phone, password=v["pin"], first_name=v["first_name"].strip(),
                                            last_name=v.get("last_name", "").strip(), role=v["role"],
                                            language=v["language"])
            if user.is_worker:
                WorkerProfile.objects.create(user=user, city=user.city)
            elif user.is_agency:
                Agency.objects.create(owner=user, name=v["agency_name"].strip(), phone=user.phone, city=user.city)
        return Response(auth_payload(user, request), status=status.HTTP_201_CREATED)


class PinForgotView(_Base):
    throttle_scope = "pin_reset"

    @extend_schema(request=PhoneSerializer, responses={200: None})
    def post(self, request):
        phone = normalize_phone(request.data.get("phone"))
        if not phone:
            return error("phone_invalid", "Enter a valid phone number.")
        user = User.objects.filter(phone=phone, is_active=True).first()
        payload = {"sent": True, "expires_in": CODE_MINUTES * 60}
        if user:
            code = f"{secrets.randbelow(10 ** 6):06d}"
            user.pin_reset_codes.filter(used_at__isnull=True).update(used_at=timezone.now())
            PinResetCode.objects.create(user=user, code_hash=make_password(code),
                                        expires_at=timezone.now() + timedelta(minutes=CODE_MINUTES))
            send_sms(phone, f"Degaf: your PIN reset code is {code}. It expires in {CODE_MINUTES} minutes.")
            if settings.DEBUG:
                payload["debug_code"] = code  # development only: no SMS gateway yet
        return Response(payload)


class PinResetView(_Base):
    @extend_schema(request=PinResetSerializer, responses={200: None})
    def post(self, request):
        phone = normalize_phone(request.data.get("phone"))
        code = str(request.data.get("code") or "").strip()
        pin = str(request.data.get("pin") or "")
        user = User.objects.filter(phone=phone, is_active=True).first() if phone else None
        record = user.pin_reset_codes.filter(used_at__isnull=True).first() if user else None
        if not record or record.expires_at < timezone.now():
            return error("code_expired", "This code has expired. Request a new one.")
        if record.attempts >= 5:
            return error("code_expired", "Too many wrong codes. Request a new one.")
        if not check_password(code, record.code_hash):
            record.attempts += 1
            record.save(update_fields=["attempts"])
            return error("code_invalid", "The code is incorrect.")
        if problem := pin_problem(pin):
            return problem
        with transaction.atomic():
            record.used_at = timezone.now()
            record.save(update_fields=["used_at"])
            user.set_password(pin)
            user.pin_failed_attempts = 0
            user.pin_locked_until = None
            user.is_phone_verified = True  # they proved they own the phone
            user.save(update_fields=["password", "pin_failed_attempts", "pin_locked_until", "is_phone_verified"])
        return Response(auth_payload(user, request))


class PinChangeView(APIView):
    permission_classes = (permissions.IsAuthenticated,)

    @extend_schema(request=None, responses={204: None})
    def post(self, request):
        if not request.user.check_password(str(request.data.get("current_pin") or "")):
            return error("wrong_pin", "Your current PIN is incorrect.")
        pin = str(request.data.get("new_pin") or "")
        if problem := pin_problem(pin):
            return problem
        request.user.set_password(pin)
        request.user.save(update_fields=["password"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class DeleteAccountView(APIView):
    """Permanently delete the signed-in account (App Store 5.1.1(v) / Google Play account deletion).

    Personal data is erased. Completed bookings, reviews and payments stay for accounting and
    legal records but are no longer linked to a name, phone or email.
    """

    permission_classes = (permissions.IsAuthenticated,)

    @extend_schema(request=None, responses={204: None})
    def post(self, request):
        user = request.user
        if not user.check_password(str(request.data.get("pin") or "")):
            return error("wrong_pin", "Your PIN is incorrect.")
        if user.is_superuser:
            return error("not_allowed", "Administrator accounts can't be deleted from the app.")
        anonymize_user(user)
        return Response(status=status.HTTP_204_NO_CONTENT)


@transaction.atomic
def anonymize_user(user):
    from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

    for token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=token)
    if user.avatar:
        user.avatar.delete(save=False)
    profile = getattr(user, "worker_profile", None)
    if profile:
        for cred in profile.credentials.all():
            if cred.document:
                cred.document.delete(save=False)
        profile.credentials.all().delete()
        for item in profile.portfolio.all():
            if item.image:
                item.image.delete(save=False)
        profile.portfolio.all().delete()
        if profile.id_document:
            profile.id_document.delete(save=False)
        profile.bio = profile.headline = ""
        profile.skills = []
        profile.is_active = profile.is_available = profile.is_featured = False
        profile.save()
    agency = getattr(user, "owned_agency", None)
    if agency:
        agency.is_active = False
        agency.save(update_fields=["is_active"])
    user.pin_reset_codes.all().delete()
    user.first_name, user.last_name = "Deleted", "user"
    user.phone = f"del{user.pk}"[:16]
    user.email = None
    user.address = user.sub_city = user.push_token = ""
    user.is_active = False
    user.set_unusable_password()
    user.save()
