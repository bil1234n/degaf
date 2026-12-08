from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _
from django.utils.text import slugify

from apps.core.geo import Source
from apps.core.models import TimeStampedModel


class VerificationStatus(models.TextChoices):
    PENDING = "pending", _("Pending review")
    VERIFIED = "verified", _("Verified")
    REJECTED = "rejected", _("Rejected")


class Agency(TimeStampedModel):
    """An agency or company that employs/manages workers on the platform."""

    class Type(models.TextChoices):
        AGENCY = "agency", _("Agency")
        COMPANY = "company", _("Company")

    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="owned_agency")
    name = models.CharField(max_length=150)
    slug = models.SlugField(max_length=170, unique=True, blank=True)
    agency_type = models.CharField(max_length=10, choices=Type.choices, default=Type.AGENCY)
    logo = models.ImageField(max_length=255, upload_to="agencies/logos/", null=True, blank=True)
    cover_image = models.ImageField(max_length=255, upload_to="agencies/covers/", null=True, blank=True)
    description = models.TextField(blank=True)
    founded_year = models.PositiveIntegerField(null=True, blank=True)

    # Legal
    license_number = models.CharField(max_length=60, blank=True)
    tin_number = models.CharField("TIN number", max_length=30, blank=True)
    license_document = models.FileField(max_length=255, upload_to="agencies/licenses/", null=True, blank=True)
    verification_status = models.CharField(
        max_length=10, choices=VerificationStatus.choices, default=VerificationStatus.PENDING, db_index=True
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=255, blank=True)

    # Contact
    phone = models.CharField(max_length=16, blank=True)
    email = models.EmailField(blank=True)
    website = models.URLField(blank=True)
    city = models.CharField(max_length=80, default="Addis Ababa")
    address = models.CharField(max_length=255, blank=True)
    sub_city = models.CharField(max_length=80, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    location_source = models.CharField(max_length=10, choices=Source.CHOICES, default=Source.AREA)
    location_updated_at = models.DateTimeField(null=True, blank=True)

    # Where the rest of a job price paid online is sent for team jobs (Chapa split payment).
    payout_bank_code = models.CharField(max_length=20, blank=True)
    payout_bank_name = models.CharField(max_length=80, blank=True)
    payout_account_name = models.CharField(max_length=120, blank=True)
    payout_account_number = models.CharField(max_length=40, blank=True)
    chapa_subaccount_id = models.CharField(max_length=64, blank=True)

    # Aggregates (kept in sync by apps.workers.services.refresh_agency_stats)
    average_rating = models.DecimalField(max_digits=3, decimal_places=2, default=0)
    total_reviews = models.PositiveIntegerField(default=0)
    completed_jobs = models.PositiveIntegerField(default=0)

    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("-average_rating", "name")
        verbose_name_plural = "agencies"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name)[:150] or "agency"
            slug, n = base, 1
            while Agency.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                n += 1
                slug = f"{base}-{n}"
            self.slug = slug
        super().save(*args, **kwargs)

    @property
    def is_verified(self):
        return self.verification_status == VerificationStatus.VERIFIED


class AgencyInvitation(TimeStampedModel):
    """An agency invites a worker, or a worker asks to join an agency."""

    class Direction(models.TextChoices):
        INVITE = "invite", _("Agency invited worker")
        REQUEST = "request", _("Worker requested to join")

    class Status(models.TextChoices):
        PENDING = "pending", _("Pending")
        ACCEPTED = "accepted", _("Accepted")
        DECLINED = "declined", _("Declined")
        CANCELLED = "cancelled", _("Cancelled")

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="invitations")
    worker = models.ForeignKey("workers.WorkerProfile", on_delete=models.CASCADE, related_name="agency_invitations")
    direction = models.CharField(max_length=10, choices=Direction.choices, default=Direction.INVITE)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    message = models.CharField(max_length=255, blank=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at",)
        constraints = [
            models.UniqueConstraint(
                fields=["agency", "worker"], condition=models.Q(status="pending"), name="unique_pending_invitation"
            )
        ]

    def __str__(self):
        return f"{self.agency} ↔ {self.worker} ({self.status})"
