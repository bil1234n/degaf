from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.core.validators import RegexValidator
from django.db import models
from django.utils.translation import gettext_lazy as _
from django.utils import timezone

phone_validator = RegexValidator(
    regex=r"^\+?\d{9,15}$",
    message="Enter a valid phone number, e.g. +251911223344.",
)


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, phone, password, **extra):
        if not phone:
            raise ValueError("Users must have a phone number.")
        email = extra.pop("email", None)
        user = self.model(phone=phone, email=self.normalize_email(email) if email else None, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, phone, password=None, **extra):
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(phone, password, **extra)

    def create_superuser(self, phone, password=None, **extra):
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        extra.setdefault("role", User.Role.ADMIN)
        if not extra["is_staff"] or not extra["is_superuser"]:
            raise ValueError("Superuser must have is_staff=True and is_superuser=True.")
        return self._create_user(phone, password, **extra)


class User(AbstractBaseUser, PermissionsMixin):
    """Platform account. Phone number is the login identifier (email also works)."""

    class Role(models.TextChoices):
        CUSTOMER = "customer", _("Customer")
        WORKER = "worker", _("Worker / Professional")
        AGENCY = "agency", _("Agency / Company")
        ADMIN = "admin", _("Platform Admin")

    class Language(models.TextChoices):
        AMHARIC = "am", _("አማርኛ (Amharic)")
        ENGLISH = "en", _("English")
        OROMO = "om", _("Afaan Oromoo")
        ARABIC = "ar", _("العربية (Arabic)")

    phone = models.CharField(max_length=16, unique=True, validators=[phone_validator])
    email = models.EmailField(unique=True, null=True, blank=True)
    first_name = models.CharField(max_length=80)
    last_name = models.CharField(max_length=80, blank=True)
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.CUSTOMER, db_index=True)
    avatar = models.ImageField(max_length=255, upload_to="avatars/%Y/%m/", null=True, blank=True)
    city = models.CharField(max_length=80, blank=True, default="Addis Ababa")
    sub_city = models.CharField(max_length=80, blank=True)
    address = models.CharField(max_length=255, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    language = models.CharField(max_length=2, choices=Language.choices, default=Language.AMHARIC)
    push_token = models.CharField(max_length=255, blank=True, help_text="Expo push notification token")

    is_phone_verified = models.BooleanField(default=False)
    # PIN sign-in protection: lock the account for a while after repeated wrong PINs.
    pin_failed_attempts = models.PositiveSmallIntegerField(default=0)
    pin_locked_until = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(default=timezone.now)

    objects = UserManager()

    USERNAME_FIELD = "phone"
    REQUIRED_FIELDS = ["first_name"]

    class Meta:
        ordering = ("-date_joined",)
        indexes = [models.Index(fields=["role", "city"])]

    def __str__(self):
        return f"{self.full_name} ({self.phone})"

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def is_customer(self):
        return self.role == self.Role.CUSTOMER

    @property
    def is_worker(self):
        return self.role == self.Role.WORKER

    @property
    def is_agency(self):
        return self.role == self.Role.AGENCY


class PinResetCode(models.Model):
    """One-time SMS code used to set a new PIN. Only a hash of the code is stored."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="pin_reset_codes")
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)
