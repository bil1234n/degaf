from django import forms
from django.contrib.auth import password_validation
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User, phone_validator
from apps.agencies.models import Agency
from apps.workers.models import ServiceCategory, WorkerProfile

ROLE_CHOICES = [
    ("customer", _("Customer")),
    ("worker", _("Professional / worker")),
    ("agency", _("Agency or company owner")),
    ("admin", _("Staff member (console access)")),
]


class LoginForm(forms.Form):
    identifier = forms.CharField(label=_("Phone or email"))
    password = forms.CharField(label=_("Password"), widget=forms.PasswordInput)


def _check_unique(field, value, exclude_pk=None):
    if not value:
        return value
    qs = User.objects.filter(**{f"{field}__iexact": value})
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    if qs.exists():
        raise forms.ValidationError(_("Another account already uses this %(field)s.") % {
            "field": _("phone number") if field == "phone" else _("email")})
    return value


def check_secret(value, staff, user=None):
    """App users sign in with a 6-digit PIN; console staff need a strong password."""
    if staff:
        password_validation.validate_password(value, user)
        return
    import re

    from apps.accounts.pin import WEAK_PINS

    if not re.fullmatch(r"\d{6}", value or ""):
        raise forms.ValidationError(_("App users sign in with a PIN of exactly 6 digits."))
    if value in WEAK_PINS:
        raise forms.ValidationError(_("This PIN is too easy to guess (like 123456 or 121212). Choose another one."))


class UserCreateForm(forms.Form):
    role = forms.ChoiceField(label=_("Account type"), choices=ROLE_CHOICES, initial="customer")
    first_name = forms.CharField(label=_("First name"), max_length=80)
    last_name = forms.CharField(label=_("Last name"), max_length=80, required=False)
    phone = forms.CharField(label=_("Phone number"), max_length=16, validators=[phone_validator],
                            widget=forms.TextInput(attrs={"placeholder": "+251911223344"}))
    email = forms.EmailField(label=_("Email"), required=False)
    city = forms.CharField(label=_("City"), max_length=80, initial="Addis Ababa", required=False)
    sub_city = forms.CharField(label=_("Sub-city"), max_length=80, required=False)
    language = forms.ChoiceField(label=_("Language"), choices=User.Language.choices, initial="en")
    password1 = forms.CharField(label=_("PIN or password"), widget=forms.PasswordInput(render_value=True),
                                help_text=_("App users: a 6-digit PIN. Console staff: a strong password (8+ characters)."))
    password2 = forms.CharField(label=_("Confirm PIN or password"), widget=forms.PasswordInput(render_value=True))
    is_superuser = forms.BooleanField(label=_("Full administrator rights"), required=False,
                                      help_text=_("Can manage everything, including other staff."))
    # worker
    category = forms.ModelChoiceField(label=_("Main service"), queryset=ServiceCategory.objects.filter(is_active=True),
                                      required=False)
    headline = forms.CharField(label=_("Professional headline"), max_length=120, required=False)
    qualification_level = forms.ChoiceField(label=_("Education"), choices=WorkerProfile.Qualification.choices,
                                            initial="skilled", required=False)
    years_of_experience = forms.IntegerField(label=_("Years of experience"), min_value=0, max_value=70, initial=0,
                                             required=False)
    rate = forms.DecimalField(label=_("Rate (ETB)"), min_value=0, decimal_places=2, initial=0, required=False)
    price_unit = forms.ChoiceField(label=_("Charged"), choices=WorkerProfile.PriceUnit.choices, initial="hour",
                                   required=False)
    # agency
    agency_name = forms.CharField(label=_("Agency / company name"), max_length=150, required=False)
    agency_type = forms.ChoiceField(label=_("Business type"), choices=Agency.Type.choices, initial="agency",
                                    required=False)
    license_number = forms.CharField(label=_("Business license number"), max_length=60, required=False)
    verify = forms.BooleanField(label=_("Mark as verified now"), required=False,
                                help_text=_("Only if you have already checked their documents."))

    def __init__(self, *args, can_grant_superuser=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not can_grant_superuser:
            del self.fields["is_superuser"]

    def clean_phone(self):
        return _check_unique("phone", self.cleaned_data["phone"].replace(" ", ""))

    def clean_email(self):
        return _check_unique("email", self.cleaned_data.get("email")) or None

    def clean(self):
        data = super().clean()
        p1, p2 = data.get("password1"), data.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", _("The two entries don't match."))
        elif p1:
            try:
                check_secret(p1, data.get("role") == "admin",
                             User(first_name=data.get("first_name", ""), phone=data.get("phone", "")))
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        role = data.get("role")
        if role == "worker" and not data.get("category"):
            self.add_error("category", _("Choose the main service for this professional."))
        if role == "agency" and not data.get("agency_name"):
            self.add_error("agency_name", _("Enter the agency or company name."))
        return data

    @transaction.atomic
    def save(self):
        d = self.cleaned_data
        role = d["role"]
        is_staff = role == "admin"
        user = User.objects.create_user(
            phone=d["phone"], password=d["password1"], email=d.get("email"), first_name=d["first_name"],
            last_name=d.get("last_name", ""), city=d.get("city") or "Addis Ababa", sub_city=d.get("sub_city", ""),
            language=d["language"], role=User.Role.ADMIN if is_staff else role, is_staff=is_staff,
            is_superuser=bool(d.get("is_superuser")) and is_staff,
        )
        if role == "worker":
            profile = WorkerProfile.objects.create(
                user=user, primary_category=d["category"], headline=d.get("headline", ""),
                qualification_level=d.get("qualification_level") or "skilled",
                years_of_experience=d.get("years_of_experience") or 0, rate=d.get("rate") or 0,
                price_unit=d.get("price_unit") or "hour", city=user.city, sub_city=user.sub_city,
                verification_status=WorkerProfile.Verification.VERIFIED if d.get("verify") else
                WorkerProfile.Verification.UNVERIFIED,
            )
            profile.categories.add(d["category"])
        elif role == "agency":
            from django.utils import timezone

            Agency.objects.create(
                owner=user, name=d["agency_name"], agency_type=d.get("agency_type") or "agency",
                license_number=d.get("license_number", ""), phone=user.phone, email=user.email or "",
                city=user.city,
                verification_status="verified" if d.get("verify") else "pending",
                verified_at=timezone.now() if d.get("verify") else None,
            )
        return user


class UserEditForm(forms.ModelForm):
    new_password = forms.CharField(label=_("New PIN"), required=False,
                                   widget=forms.PasswordInput(render_value=True),
                                   help_text=_("Leave empty to keep the current PIN."))

    class Meta:
        model = User
        fields = ("first_name", "last_name", "phone", "email", "city", "sub_city", "address", "language",
                  "is_active", "is_staff", "is_phone_verified")
        labels = {
            "first_name": _("First name"), "last_name": _("Last name"), "phone": _("Phone number"),
            "email": _("Email"), "city": _("City"), "sub_city": _("Sub-city"), "address": _("Address"),
            "language": _("Language"), "is_active": _("Account is active"),
            "is_staff": _("Can access the console"), "is_phone_verified": _("Phone number verified"),
        }

    def clean_phone(self):
        return _check_unique("phone", self.cleaned_data["phone"].replace(" ", ""), self.instance.pk)

    def clean_email(self):
        return _check_unique("email", self.cleaned_data.get("email"), self.instance.pk) or None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["new_password"]
        if self.instance.is_staff:
            field.label = _("New password")
            field.help_text = _("Leave empty to keep the current password. At least 8 characters, not only numbers.")
        else:
            field.help_text = _("Leave empty to keep the current PIN. The user signs in to the app with these 6 digits.")
            field.widget.attrs.update({"inputmode": "numeric", "maxlength": "6", "autocomplete": "off",
                                       "placeholder": "••••••"})

    @property
    def uses_password(self):
        return self.instance.is_staff

    def clean(self):
        data = super().clean()
        pw = data.get("new_password")
        if pw:
            try:
                check_secret(pw, bool(data.get("is_staff")), self.instance)
            except forms.ValidationError as exc:
                self.add_error("new_password", exc)
        return data

    def save(self, commit=True):
        user = super().save(commit=False)
        if self.cleaned_data.get("new_password"):
            user.set_password(self.cleaned_data["new_password"])
            user.pin_failed_attempts = 0  # a new PIN also lifts a lockout
            user.pin_locked_until = None
        if commit:
            user.save()
        return user


class ProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ("first_name", "last_name", "phone", "email", "city", "sub_city", "address", "language", "avatar")
        labels = {
            "first_name": _("First name"), "last_name": _("Last name"), "phone": _("Phone number"),
            "email": _("Email"), "city": _("City"), "sub_city": _("Sub-city"), "address": _("Address"),
            "language": _("Language"), "avatar": _("Profile photo"),
        }
        widgets = {"avatar": forms.FileInput(attrs={"accept": "image/*"})}

    def clean_phone(self):
        return _check_unique("phone", self.cleaned_data["phone"].replace(" ", ""), self.instance.pk)

    def clean_email(self):
        return _check_unique("email", self.cleaned_data.get("email"), self.instance.pk) or None
