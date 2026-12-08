import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _
from django.utils import timezone

from apps.core.models import TimeStampedModel


class MembershipPlan(TimeStampedModel):
    """A paid (or free) tier that unlocks visibility and lower commission."""

    class Tier(models.TextChoices):
        FREE = "free", _("Free")
        SILVER = "silver", _("Silver")
        GOLD = "gold", _("Gold")
        PLATINUM = "platinum", _("Platinum")

    class Audience(models.TextChoices):
        WORKER = "worker", _("Workers")
        AGENCY = "agency", _("Agencies & Companies")

    name = models.CharField(max_length=60)
    slug = models.SlugField(unique=True)
    tier = models.CharField(max_length=12, choices=Tier.choices, default=Tier.FREE)
    audience = models.CharField(max_length=10, choices=Audience.choices, default=Audience.WORKER)
    tagline = models.CharField(max_length=140, blank=True)
    price_monthly = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    price_yearly = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    commission_percent = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal("15.00"),
        help_text="Platform commission taken from each completed booking.",
    )
    max_active_bookings = models.PositiveIntegerField(default=3, help_text="0 = unlimited")
    max_categories = models.PositiveIntegerField(default=1, help_text="Service categories a worker may list")
    max_workers = models.PositiveIntegerField(default=0, help_text="Agencies only. 0 = unlimited")
    priority_boost = models.PositiveIntegerField(default=0, help_text="Added to search ranking score")
    featured_listing = models.BooleanField(default=False)
    verified_badge = models.BooleanField(default=False)
    analytics = models.BooleanField(default=False)
    features = models.JSONField(default=list, blank=True, help_text="Bullet points shown in the app")
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ("audience", "sort_order", "price_monthly")

    def __str__(self):
        return f"{self.name} ({self.get_audience_display()})"

    @property
    def is_free(self):
        return self.price_monthly == 0 and self.price_yearly == 0


class Subscription(TimeStampedModel):
    class Status(models.TextChoices):
        PENDING_PAYMENT = "pending_payment", _("Pending payment")
        ACTIVE = "active", _("Active")
        EXPIRED = "expired", _("Expired")
        CANCELLED = "cancelled", _("Cancelled")

    class Cycle(models.TextChoices):
        MONTHLY = "monthly", _("Monthly")
        YEARLY = "yearly", _("Yearly")

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="subscriptions")
    plan = models.ForeignKey(MembershipPlan, on_delete=models.PROTECT, related_name="subscriptions")
    billing_cycle = models.CharField(max_length=10, choices=Cycle.choices, default=Cycle.MONTHLY)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING_PAYMENT, db_index=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    payment_method = models.CharField(max_length=20, blank=True)
    payment_reference = models.CharField(max_length=64, unique=True, default="", blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    auto_renew = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.user} → {self.plan.name} [{self.status}]"

    def save(self, *args, **kwargs):
        if not self.payment_reference:
            self.payment_reference = f"DGS-{uuid.uuid4().hex[:12].upper()}"
        super().save(*args, **kwargs)

    @property
    def is_current(self):
        return self.status == self.Status.ACTIVE and (self.expires_at is None or self.expires_at > timezone.now())

    def activate(self, payment_method=""):
        now = timezone.now()
        days = 365 if self.billing_cycle == self.Cycle.YEARLY else 30
        # Only one active subscription per user at a time.
        Subscription.objects.filter(user=self.user, status=self.Status.ACTIVE).exclude(pk=self.pk).update(
            status=self.Status.CANCELLED
        )
        self.status = self.Status.ACTIVE
        self.started_at = now
        self.expires_at = None if self.plan.is_free else now + timedelta(days=days)
        if payment_method:
            self.payment_method = payment_method
        self.save()


def active_plan_for(user):
    """Return the user's current MembershipPlan, falling back to the free plan."""
    sub = (
        Subscription.objects.select_related("plan")
        .filter(user=user, status=Subscription.Status.ACTIVE)
        .order_by("-started_at")
        .first()
    )
    if sub and sub.is_current:
        return sub.plan
    audience = MembershipPlan.Audience.AGENCY if user.is_agency else MembershipPlan.Audience.WORKER
    return MembershipPlan.objects.filter(audience=audience, tier=MembershipPlan.Tier.FREE, is_active=True).first()
