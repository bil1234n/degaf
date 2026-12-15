from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from apps.core.geo import Source
from django.utils.translation import gettext_lazy as _
from django.utils.text import slugify

from apps.core.models import TimeStampedModel


class ServiceCategory(TimeStampedModel):
    """A type of work: Painter, Mechanic, Babysitter, Photographer ..."""

    name = models.CharField(max_length=80, unique=True)
    name_am = models.CharField("Name (Amharic)", max_length=80, blank=True)
    name_om = models.CharField("Name (Afaan Oromo)", max_length=80, blank=True)
    name_ar = models.CharField("Name (Arabic)", max_length=80, blank=True)
    slug = models.SlugField(max_length=90, unique=True, blank=True)
    description = models.CharField(max_length=255, blank=True)
    icon = models.CharField(max_length=50, default="briefcase-outline", help_text="Ionicons icon name used by the app")
    image = models.ImageField(max_length=255, upload_to="categories/", null=True, blank=True,
                              help_text="Square illustration or 3D icon (PNG with transparent background works best).")
    color = models.CharField(max_length=7, default="#0B8F7A")
    booking_fee_percent = models.DecimalField(
        "Booking fee %", max_digits=5, decimal_places=2, null=True, blank=True,
        help_text="Leave empty to use the default commission rate.")
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "name")
        verbose_name_plural = "service categories"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)


class WorkerQuerySet(models.QuerySet):
    def public(self):
        return (
            self.filter(is_active=True, user__is_active=True)
            .select_related("user", "agency", "primary_category")
            .prefetch_related("categories")
            .with_presence()
        )

    def with_presence(self):
        """Adds is_busy: the professional is on a job right now (travelling or working)."""
        from django.apps import apps
        from django.db.models import Exists, OuterRef

        booking = apps.get_model("bookings", "Booking")
        return self.annotate(is_busy=Exists(booking.objects.filter(
            worker=OuterRef("pk"), status__in=("on_the_way", "arrived", "in_progress"))))


class WorkerProfile(TimeStampedModel):
    """Professional profile for a user with role=worker."""

    class Qualification(models.TextChoices):
        SKILLED = "skilled", _("Skilled (no formal certificate)")
        TRAINING = "training", _("Short training certificate")
        TVET = "tvet", _("TVET / Vocational certificate")
        DIPLOMA = "diploma", _("Diploma")
        BACHELORS = "bachelors", _("Bachelor's degree")
        MASTERS = "masters", _("Master's degree or higher")

    class EmploymentType(models.TextChoices):
        INDEPENDENT = "independent", _("Independent")
        AGENCY = "agency", _("Under an agency")
        COMPANY = "company", _("Under a company")

    class PriceUnit(models.TextChoices):
        HOUR = "hour", _("per hour")
        DAY = "day", _("per day")
        JOB = "job", _("per job")

    class Verification(models.TextChoices):
        UNVERIFIED = "unverified", _("Unverified")
        PENDING = "pending", _("Pending review")
        VERIFIED = "verified", _("Verified")
        REJECTED = "rejected", _("Rejected")

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="worker_profile")
    headline = models.CharField(max_length=120, blank=True, help_text="e.g. 'Interior painter with 8 years experience'")
    bio = models.TextField(blank=True)
    primary_category = models.ForeignKey(
        ServiceCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name="primary_workers"
    )
    categories = models.ManyToManyField(ServiceCategory, blank=True, related_name="workers")
    skills = models.JSONField(default=list, blank=True, help_text="Free-form list of skills/tags")
    languages = models.JSONField(default=list, blank=True)

    qualification_level = models.CharField(max_length=12, choices=Qualification.choices, default=Qualification.SKILLED)
    years_of_experience = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(70)])

    employment_type = models.CharField(
        max_length=12, choices=EmploymentType.choices, default=EmploymentType.INDEPENDENT
    )
    agency = models.ForeignKey(
        "agencies.Agency", on_delete=models.SET_NULL, null=True, blank=True, related_name="workers"
    )

    rate = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    price_unit = models.CharField(max_length=5, choices=PriceUnit.choices, default=PriceUnit.HOUR)

    city = models.CharField(max_length=80, default="Addis Ababa", db_index=True)
    sub_city = models.CharField(max_length=80, blank=True)
    service_radius_km = models.PositiveSmallIntegerField(default=10)
    # Work base shown on the NearBy map (only an approximate position is made public).
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    location_source = models.CharField(max_length=10, choices=Source.CHOICES, default=Source.AREA,
                                       help_text="Where the map position comes from.")
    location_updated_at = models.DateTimeField(null=True, blank=True)
    is_available = models.BooleanField(default=True, db_index=True)
    availability_note = models.CharField(max_length=140, blank=True, help_text="e.g. 'Mon–Sat, 8am–6pm'")
    last_seen_at = models.DateTimeField(null=True, blank=True, db_index=True,
                                        help_text="Last time the professional's app was open.")

    # Where the rest of a job price paid online is sent (Chapa split payment).
    payout_bank_code = models.CharField(max_length=20, blank=True)
    payout_bank_name = models.CharField(max_length=80, blank=True)
    payout_account_name = models.CharField(max_length=120, blank=True)
    payout_account_number = models.CharField(max_length=40, blank=True)
    chapa_subaccount_id = models.CharField(max_length=64, blank=True)

    verification_status = models.CharField(
        max_length=12, choices=Verification.choices, default=Verification.UNVERIFIED, db_index=True
    )
    id_document = models.FileField(max_length=255, upload_to="workers/ids/", null=True, blank=True)

    # Aggregates, recalculated by services.refresh_worker_stats()
    average_rating = models.DecimalField(max_digits=3, decimal_places=2, default=0, db_index=True)
    total_reviews = models.PositiveIntegerField(default=0)
    total_bookings = models.PositiveIntegerField(default=0)
    completed_jobs = models.PositiveIntegerField(default=0)
    cancelled_jobs = models.PositiveIntegerField(default=0)
    success_rate = models.DecimalField(
        max_digits=5, decimal_places=2, default=0,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text="Completed jobs as a % of jobs the worker committed to.",
    )
    profile_views = models.PositiveIntegerField(default=0)
    rank_score = models.DecimalField(max_digits=8, decimal_places=2, default=0, db_index=True)
    is_featured = models.BooleanField(default=False, db_index=True)
    is_active = models.BooleanField(default=True)

    objects = WorkerQuerySet.as_manager()

    class Meta:
        ordering = ("-rank_score", "-average_rating")

    def __str__(self):
        return f"{self.user.full_name} – {self.primary_category or 'Worker'}"

    @property
    def is_verified(self):
        return self.verification_status == self.Verification.VERIFIED

    @property
    def has_formal_education(self):
        return self.qualification_level not in (self.Qualification.SKILLED,)

    @property
    def level(self):
        """Human-friendly experience badge derived from completed work."""
        if self.completed_jobs >= 100 and self.average_rating >= Decimal("4.7"):
            return "Elite"
        if self.completed_jobs >= 40 and self.average_rating >= Decimal("4.5"):
            return "Top Rated"
        if self.completed_jobs >= 10:
            return "Rising Talent"
        return "New"


class Credential(TimeStampedModel):
    """Degree, certificate, license or training record uploaded by a worker."""

    class Type(models.TextChoices):
        DEGREE = "degree", _("University degree")
        DIPLOMA = "diploma", _("Diploma")
        CERTIFICATE = "certificate", _("Certificate (TVET / COC)")
        TRAINING = "training", _("Training / Course")
        LICENSE = "license", _("Professional / Driving license")
        AWARD = "award", _("Award / Recognition")
        OTHER = "other", _("Other")

    class Status(models.TextChoices):
        PENDING = "pending", _("Pending review")
        VERIFIED = "verified", _("Verified")
        REJECTED = "rejected", _("Rejected")

    worker = models.ForeignKey(WorkerProfile, on_delete=models.CASCADE, related_name="credentials")
    credential_type = models.CharField(max_length=12, choices=Type.choices)
    title = models.CharField(max_length=150, help_text="e.g. BSc Mechanical Engineering, COC Level III Painting")
    institution = models.CharField(max_length=150, blank=True)
    field_of_study = models.CharField(max_length=120, blank=True)
    year_obtained = models.PositiveSmallIntegerField(null=True, blank=True)
    expires_on = models.DateField(null=True, blank=True)
    document = models.FileField(max_length=255, upload_to="workers/credentials/%Y/", null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ("-year_obtained", "-created_at")

    def __str__(self):
        return f"{self.title} ({self.get_status_display()})"


class PortfolioItem(TimeStampedModel):
    worker = models.ForeignKey(WorkerProfile, on_delete=models.CASCADE, related_name="portfolio")
    category = models.ForeignKey(ServiceCategory, on_delete=models.SET_NULL, null=True, blank=True)
    title = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    image = models.ImageField(max_length=255, upload_to="workers/portfolio/%Y/")
    completed_on = models.DateField(null=True, blank=True)

    def __str__(self):
        return self.title


class FavoriteWorker(TimeStampedModel):
    """Customers can save workers they like."""

    customer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="favorites")
    worker = models.ForeignKey(WorkerProfile, on_delete=models.CASCADE, related_name="favorited_by")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["customer", "worker"], name="unique_favorite")]
