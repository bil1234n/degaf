from django.contrib.auth import authenticate, password_validation
from django.db import transaction
from django.utils.translation import gettext
from rest_framework import serializers
from rest_framework_simplejwt.tokens import RefreshToken

from .models import User


def tokens_for(user):
    refresh = RefreshToken.for_user(user)
    refresh["role"] = user.role
    refresh["name"] = user.full_name
    return {"refresh": str(refresh), "access": str(refresh.access_token)}


class UserSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(read_only=True)
    worker_profile_id = serializers.SerializerMethodField()
    agency_id = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = (
            "id", "phone", "email", "first_name", "last_name", "full_name", "role",
            "avatar", "city", "sub_city", "address", "latitude", "longitude", "language",
            "is_phone_verified", "date_joined", "worker_profile_id", "agency_id",
        )
        read_only_fields = ("id", "phone", "role", "is_phone_verified", "date_joined")

    def get_worker_profile_id(self, obj) -> int | None:
        profile = getattr(obj, "worker_profile", None)
        return profile.id if profile else None

    def get_agency_id(self, obj) -> int | None:
        agency = getattr(obj, "owned_agency", None)
        return agency.id if agency else None


class PublicUserSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(read_only=True)

    class Meta:
        model = User
        fields = ("id", "first_name", "last_name", "full_name", "avatar", "city")


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, style={"input_type": "password"})
    role = serializers.ChoiceField(
        choices=[User.Role.CUSTOMER, User.Role.WORKER, User.Role.AGENCY], default=User.Role.CUSTOMER
    )
    # Agency-only
    agency_name = serializers.CharField(required=False, allow_blank=True, write_only=True)
    agency_type = serializers.ChoiceField(
        choices=[("agency", "Agency"), ("company", "Company")], required=False, write_only=True
    )
    # Worker-only
    headline = serializers.CharField(required=False, allow_blank=True, write_only=True)

    class Meta:
        model = User
        fields = (
            "phone", "email", "password", "first_name", "last_name", "role", "city",
            "sub_city", "language", "agency_name", "agency_type", "headline",
        )

    def validate_email(self, value):
        if value and User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError(gettext("An account with this email already exists."))
        return value or None

    def validate(self, attrs):
        password_validation.validate_password(attrs["password"], User(**{
            k: v for k, v in attrs.items() if k in ("phone", "email", "first_name", "last_name")
        }))
        if attrs.get("role") == User.Role.AGENCY and not attrs.get("agency_name"):
            raise serializers.ValidationError({"agency_name": gettext("Agency or company name is required.")})
        return attrs

    @transaction.atomic
    def create(self, validated):
        from apps.agencies.models import Agency
        from apps.workers.models import WorkerProfile

        agency_name = validated.pop("agency_name", "")
        agency_type = validated.pop("agency_type", "agency")
        headline = validated.pop("headline", "")
        password = validated.pop("password")
        user = User.objects.create_user(password=password, **validated)

        if user.is_worker:
            WorkerProfile.objects.create(user=user, headline=headline, city=user.city)
        elif user.is_agency:
            Agency.objects.create(
                owner=user, name=agency_name, agency_type=agency_type,
                phone=user.phone, email=user.email or "", city=user.city,
            )
        return user


class LoginSerializer(serializers.Serializer):
    identifier = serializers.CharField(help_text="Phone number or email")
    password = serializers.CharField(write_only=True, style={"input_type": "password"})

    def validate(self, attrs):
        user = authenticate(self.context.get("request"), username=attrs["identifier"], password=attrs["password"])
        if not user:
            raise serializers.ValidationError(gettext("Invalid phone/email or password."))
        attrs["user"] = user
        return attrs


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True)

    def validate_current_password(self, value):
        if not self.context["request"].user.check_password(value):
            raise serializers.ValidationError(gettext("Current password is incorrect."))
        return value

    def validate_new_password(self, value):
        password_validation.validate_password(value, self.context["request"].user)
        return value


class LogoutSerializer(serializers.Serializer):
    refresh = serializers.CharField()


class PushTokenSerializer(serializers.Serializer):
    push_token = serializers.CharField(max_length=255, allow_blank=True)
