"""Console forms that replace the Django admin: professionals, credentials, portfolio,
agencies, membership plans and broadcasts. Files go to the default storage (Cloudinary
when CLOUDINARY_URL is set)."""
from django import forms
from django.core.validators import FileExtensionValidator
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.agencies.models import Agency
from apps.marketing.models import AppRelease, Banner
from apps.memberships.models import MembershipPlan
from apps.workers.models import Credential, PortfolioItem, ServiceCategory, WorkerProfile

from .forms import _check_unique

MAX_UPLOAD_MB = 8
IMAGE_EXT = ["jpg", "jpeg", "png", "webp", "heic"]
DOC_EXT = IMAGE_EXT + ["pdf"]


def _size_ok(f):
    if f and hasattr(f, "size") and f.size > MAX_UPLOAD_MB * 1024 * 1024:
        raise forms.ValidationError(_("File is too large. Maximum size is %(n)s MB.") % {"n": MAX_UPLOAD_MB})
    return f


def image_input():
    return forms.ClearableFileInput(attrs={"accept": "image/*"})


def doc_input():
    return forms.ClearableFileInput(attrs={"accept": "image/*,application/pdf"})


class ListField(forms.CharField):
    """Comma separated text <-> JSON list."""

    def prepare_value(self, value):
        return ", ".join(value) if isinstance(value, (list, tuple)) else (value or "")

    def to_python(self, value):
        return [v.strip() for v in (value or "").split(",") if v.strip()]


class LinesField(forms.CharField):
    """One item per line <-> JSON list."""
    widget = forms.Textarea(attrs={"rows": 5})

    def prepare_value(self, value):
        return "\n".join(value) if isinstance(value, (list, tuple)) else (value or "")

    def to_python(self, value):
        return [v.strip() for v in (value or "").splitlines() if v.strip()]


# --------------------------------------------------------------------------- professional
class WorkerAccountForm(forms.ModelForm):
    """The person behind the professional profile. Staff can also set a new 6-digit app PIN."""

    new_pin = forms.CharField(
        label=_("New PIN"), required=False, min_length=6, max_length=6,
        help_text=_("Leave empty to keep the current PIN. 6 digits; the professional signs in to the app with it."),
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off", "pattern": "[0-9]{6}",
                                      "placeholder": "••••••"}))
    new_pin_confirm = forms.CharField(
        label=_("Repeat new PIN"), required=False, max_length=6,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off", "pattern": "[0-9]{6}",
                                      "placeholder": "••••••"}))

    class Meta:
        model = User
        fields = ("first_name", "last_name", "phone", "email", "avatar")
        labels = {"first_name": _("First name"), "last_name": _("Last name"), "phone": _("Phone number"),
                  "email": _("Email"), "avatar": _("Profile photo")}
        widgets = {"avatar": image_input()}

    def clean_phone(self):
        return _check_unique("phone", self.cleaned_data["phone"].replace(" ", ""), self.instance.pk)

    def clean_email(self):
        return _check_unique("email", self.cleaned_data.get("email"), self.instance.pk) or None

    def clean_avatar(self):
        return _size_ok(self.cleaned_data.get("avatar"))

    def clean(self):
        from apps.accounts.pin import WEAK_PINS

        data = super().clean()
        pin, again = (data.get("new_pin") or "").strip(), (data.get("new_pin_confirm") or "").strip()
        if pin or again:
            if not pin.isdigit() or len(pin) != 6:
                self.add_error("new_pin", _("The PIN must be exactly 6 digits."))
            elif pin in WEAK_PINS:
                self.add_error("new_pin", _("This PIN is too easy to guess. Choose another."))
            elif pin != again:
                self.add_error("new_pin_confirm", _("The two PINs don't match."))
        return data

    def save(self, commit=True):
        user = super().save(commit=False)
        pin = (self.cleaned_data.get("new_pin") or "").strip()
        if pin:
            user.set_password(pin)  # the app PIN is stored like a password
            user.pin_failed_attempts = 0
            user.pin_locked_until = None
        if commit:
            user.save()
        return user


class WorkerProfileForm(forms.ModelForm):
    skills = ListField(label=_("Skills"), required=False,
                       help_text=_("Separate with commas, e.g. Interior painting, Wall putty"))
    languages = ListField(label=_("Languages spoken"), required=False, help_text=_("e.g. Amharic, English"))
    categories = forms.ModelMultipleChoiceField(
        label=_("All services offered"), queryset=ServiceCategory.objects.filter(is_active=True),
        required=False, widget=forms.CheckboxSelectMultiple)
    id_document = forms.FileField(label=_("National ID / Kebele ID"), required=False, widget=doc_input(),
                                  validators=[FileExtensionValidator(DOC_EXT)])

    class Meta:
        model = WorkerProfile
        fields = ("headline", "bio", "primary_category", "categories", "skills", "languages",
                  "qualification_level", "years_of_experience", "employment_type", "agency",
                  "rate", "price_unit", "city", "sub_city", "service_radius_km", "latitude", "longitude", "location_source",
                  "is_available", "availability_note", "verification_status", "id_document",
                  "is_featured", "is_active")
        labels = {
            "headline": _("Headline"), "bio": _("About"), "primary_category": _("Main service"),
            "qualification_level": _("Qualification"), "years_of_experience": _("Years of experience"),
            "employment_type": _("Works as"), "agency": _("Agency / company"), "rate": _("Rate (ETB)"),
            "price_unit": _("Price unit"), "city": _("City"), "sub_city": _("Sub-city"),
            "service_radius_km": _("Service radius (km)"), "is_available": _("Available for new jobs"),
            "latitude": _("Map latitude"), "longitude": _("Map longitude"),
            "availability_note": _("Working hours"), "verification_status": _("Verification status"),
            "is_featured": _("Featured on the home screen"), "is_active": _("Profile is active"),
        }
        help_texts = {"headline": _("One line shown under the name, e.g. “Interior painter with 8 years experience”."),
                      "availability_note": _("e.g. Mon–Sat, 8am–6pm"),
                      "latitude": _("e.g. 9.0108. In Google Maps, long-press the spot and copy the numbers."),
                      "longitude": _("e.g. 38.7613")}
        widgets = {"bio": forms.Textarea(attrs={"rows": 4}),
                   "latitude": forms.HiddenInput(), "longitude": forms.HiddenInput(), "location_source": forms.HiddenInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["agency"].queryset = Agency.objects.filter(is_active=True).order_by("name")
        self.fields["agency"].required = False
        self.fields["primary_category"].queryset = ServiceCategory.objects.filter(is_active=True)

    def clean_id_document(self):
        return _size_ok(self.cleaned_data.get("id_document"))

    def clean(self):
        data = super().clean()
        if data.get("employment_type") == WorkerProfile.EmploymentType.AGENCY and not data.get("agency"):
            self.add_error("agency", _("Choose the agency this professional works for."))
        if data.get("employment_type") == WorkerProfile.EmploymentType.INDEPENDENT:
            data["agency"] = None
        return data


class CredentialForm(forms.ModelForm):
    document = forms.FileField(label=_("Certificate / document photo"), required=True, widget=doc_input(),
                               validators=[FileExtensionValidator(DOC_EXT)],
                               help_text=_("JPG, PNG or PDF, up to 8 MB."))

    class Meta:
        model = Credential
        fields = ("credential_type", "title", "institution", "field_of_study", "year_obtained", "expires_on",
                  "document", "status")
        labels = {"credential_type": _("Type"), "title": _("Title"), "institution": _("Institution"),
                  "field_of_study": _("Field of study"), "year_obtained": _("Year obtained"),
                  "expires_on": _("Expires on"), "status": _("Status")}
        widgets = {"expires_on": forms.DateInput(attrs={"type": "date"})}

    def clean_document(self):
        return _size_ok(self.cleaned_data.get("document"))


class PortfolioForm(forms.ModelForm):
    image = forms.ImageField(label=_("Photo"), widget=image_input())

    class Meta:
        model = PortfolioItem
        fields = ("title", "category", "image", "completed_on", "description")
        labels = {"title": _("Title"), "category": _("Service"), "completed_on": _("Completed on"),
                  "description": _("Description")}
        widgets = {"completed_on": forms.DateInput(attrs={"type": "date"}),
                   "description": forms.Textarea(attrs={"rows": 2})}

    def clean_image(self):
        return _size_ok(self.cleaned_data.get("image"))


# --------------------------------------------------------------------------- agency
class AgencyForm(forms.ModelForm):
    license_document = forms.FileField(label=_("Business license"), required=False, widget=doc_input(),
                                       validators=[FileExtensionValidator(DOC_EXT)])

    class Meta:
        model = Agency
        fields = ("name", "agency_type", "description", "founded_year", "logo", "cover_image",
                  "license_number", "tin_number", "license_document", "verification_status",
                  "phone", "email", "website", "city", "sub_city", "address", "latitude", "longitude",
                  "location_source", "is_active")
        labels = {"name": _("Name"), "agency_type": _("Type"), "description": _("About"),
                  "founded_year": _("Founded"), "logo": _("Logo"), "cover_image": _("Cover image"),
                  "license_number": _("License number"), "tin_number": _("TIN number"),
                  "verification_status": _("Verification status"), "phone": _("Phone"), "email": _("Email"),
                  "website": _("Website"), "city": _("City"), "address": _("Address"), "is_active": _("Active"),
                  "sub_city": _("Sub-city")}
        widgets = {"logo": image_input(), "cover_image": image_input(),
                   "description": forms.Textarea(attrs={"rows": 4}),
                   "latitude": forms.HiddenInput(), "longitude": forms.HiddenInput(), "location_source": forms.HiddenInput()}

    def clean_logo(self):
        return _size_ok(self.cleaned_data.get("logo"))

    def clean_cover_image(self):
        return _size_ok(self.cleaned_data.get("cover_image"))

    def clean_license_document(self):
        return _size_ok(self.cleaned_data.get("license_document"))


# --------------------------------------------------------------------------- memberships
class PlanForm(forms.ModelForm):
    features = LinesField(label=_("Features"), required=False, help_text=_("One benefit per line. Shown in the app."))

    class Meta:
        model = MembershipPlan
        fields = ("name", "slug", "audience", "tier", "tagline", "price_monthly", "price_yearly",
                  "commission_percent", "max_active_bookings", "max_categories", "max_workers",
                  "priority_boost", "featured_listing", "verified_badge", "analytics", "features",
                  "sort_order", "is_active")
        labels = {"name": _("Plan name"), "slug": _("Code"), "audience": _("For"), "tier": _("Tier"),
                  "tagline": _("Tagline"), "price_monthly": _("Monthly price (ETB)"),
                  "price_yearly": _("Yearly price (ETB)"), "commission_percent": _("Commission (%)"),
                  "max_active_bookings": _("Active jobs at a time"), "max_categories": _("Services allowed"),
                  "max_workers": _("Team members (agencies)"), "priority_boost": _("Search boost"),
                  "featured_listing": _("Featured listing"), "verified_badge": _("Verified badge"),
                  "analytics": _("Analytics"), "sort_order": _("Display order"), "is_active": _("Available to buy")}
        help_texts = {"slug": _("Unique code, e.g. worker-gold"), "max_active_bookings": _("0 = unlimited"),
                      "max_workers": _("0 = unlimited"), "commission_percent": _("Taken from each completed booking.")}


# --------------------------------------------------------------------------- broadcast
AUDIENCES = [
    ("all", _("Everyone")),
    ("customer", _("Customers")),
    ("worker", _("Professionals")),
    ("agency", _("Agency owners")),
    ("verified", _("Verified professionals only")),
]


class BroadcastForm(forms.Form):
    audience = forms.ChoiceField(label=_("Send to"), choices=AUDIENCES)
    city = forms.CharField(label=_("City (optional)"), required=False,
                           help_text=_("Leave empty to reach every city."))
    title = forms.CharField(label=_("Title"), max_length=140)
    body = forms.CharField(label=_("Message"), widget=forms.Textarea(attrs={"rows": 4}), max_length=1000)


# --------------------------------------------------------------------------- banners
class BannerForm(forms.ModelForm):
    class Meta:
        model = Banner
        fields = ("title", "title_am", "subtitle", "subtitle_am", "cta_label", "cta_label_am", "title_om", "title_ar",
                  "subtitle_om", "subtitle_ar", "cta_label_om", "cta_label_ar", "image", "icon", "theme",
                  "link_type", "link_value", "audience", "starts_at", "ends_at", "sort_order", "is_active")
        widgets = {
            "image": image_input(),
            "title_ar": forms.TextInput(attrs={"dir": "rtl"}),
            "subtitle_ar": forms.TextInput(attrs={"dir": "rtl"}),
            "cta_label_ar": forms.TextInput(attrs={"dir": "rtl"}),
            "starts_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "ends_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        }

    def clean_image(self):
        return _size_ok(self.cleaned_data.get("image"))

    def clean(self):
        data = super().clean()
        if data.get("link_type") not in (None, "none", "search", "membership") and not data.get("link_value"):
            self.add_error("link_value", _("Enter where this banner should open."))
        if data.get("starts_at") and data.get("ends_at") and data["ends_at"] <= data["starts_at"]:
            self.add_error("ends_at", _("The end must be after the start."))
        return data



class CommissionForm(forms.ModelForm):
    """Booking fee (commission) rules, edited on Console → Commission."""

    class Meta:
        from apps.bookings.models import BookingSettings

        model = BookingSettings
        fields = ("booking_fee_percent", "min_booking_fee", "max_booking_fee", "payment_window_minutes",
                  "use_plan_rates", "refund_on_worker_cancel", "refund_on_customer_cancel",
                  "allow_cash_balance", "allow_chapa_balance", "allow_manual_payments")
        widgets = {
            "booking_fee_percent": forms.NumberInput(attrs={"step": "0.5", "min": "0", "max": "50"}),
            "min_booking_fee": forms.NumberInput(attrs={"step": "1", "min": "0"}),
            "max_booking_fee": forms.NumberInput(attrs={"step": "1", "min": "0"}),
            "payment_window_minutes": forms.NumberInput(attrs={"step": "5", "min": "5", "max": "1440"}),
        }

    def clean(self):
        data = super().clean()
        low, high = data.get("min_booking_fee"), data.get("max_booking_fee")
        if low is not None and high is not None and high < low:
            self.add_error("max_booking_fee", _("The maximum must be at least the minimum."))
        return data


class AppReleaseForm(forms.ModelForm):
    """Store versions and the update popup, edited on Console → Settings."""

    class Meta:
        model = AppRelease
        fields = ("android_version", "android_update", "android_url", "ios_version", "ios_update", "ios_url",
                  "message", "message_am", "message_om", "message_ar")
        widgets = {
            "android_update": forms.RadioSelect, "ios_update": forms.RadioSelect,
            "android_version": forms.TextInput(attrs={"placeholder": "1.0.0", "inputmode": "decimal"}),
            "ios_version": forms.TextInput(attrs={"placeholder": "1.0.0", "inputmode": "decimal"}),
            "message": forms.Textarea(attrs={"rows": 2, "placeholder": _("Faster live tracking and a new calendar.")}),
            "message_am": forms.Textarea(attrs={"rows": 2}),
            "message_om": forms.Textarea(attrs={"rows": 2}),
            "message_ar": forms.Textarea(attrs={"rows": 2, "dir": "rtl"}),
        }

    def clean(self):
        import re

        data = super().clean()
        for p in ("android", "ios"):
            version = (data.get(f"{p}_version") or "").strip()
            data[f"{p}_version"] = version
            if version and not re.fullmatch(r"\d+(\.\d+){0,3}", version):
                self.add_error(f"{p}_version", _("Use numbers like 1.2.0"))
            if data.get(f"{p}_update") not in (None, AppRelease.Update.NONE):
                if not version:
                    self.add_error(f"{p}_version", _("Enter the version that is in the store."))
                if not data.get(f"{p}_url"):
                    self.add_error(f"{p}_url", _("Add the store link so the popup can open it."))
        return data


class PaymentAccountForm(forms.ModelForm):
    """One of Degaf's accounts that customers pay booking fees and memberships into (Manual payments)."""

    class Meta:
        from apps.payments.models import PaymentAccount

        model = PaymentAccount
        fields = ("provider", "bank_name", "account_name", "account_number", "instructions", "sort_order", "is_active")
        widgets = {"instructions": forms.TextInput(attrs={"placeholder": _("e.g. Write your booking number as the reason")}),
                   "sort_order": forms.NumberInput(attrs={"min": "0", "step": "1"})}

    def clean(self):
        import re

        data = super().clean()
        number = re.sub(r"[\s-]", "", data.get("account_number") or "").lstrip("+")
        if number and not re.fullmatch(r"\d{6,20}", number):
            self.add_error("account_number", _("Use digits only (account number, or phone number for a wallet)."))
        data["account_number"] = number
        if data.get("provider") == "other" and not data.get("bank_name"):
            self.add_error("bank_name", _("Enter the bank's name."))
        return data
