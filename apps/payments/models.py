import secrets
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel


def new_tx_ref():
    return f"DG-{secrets.token_hex(6).upper()}"


class Payment(TimeStampedModel):
    """One online payment attempt through the Chapa gateway."""

    class Purpose(models.TextChoices):
        BOOKING_FEE = "booking_fee", _("Booking fee")
        BOOKING = "booking", _("Job payment (rest)")
        SUBSCRIPTION = "subscription", _("Membership payment")

    class Status(models.TextChoices):
        PENDING = "pending", _("Pending")
        SUCCESS = "success", _("Successful")
        FAILED = "failed", _("Failed")
        CANCELLED = "cancelled", _("Cancelled")

    tx_ref = models.CharField(max_length=40, unique=True, default=new_tx_ref, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="payments")
    purpose = models.CharField(max_length=15, choices=Purpose.choices)
    booking = models.ForeignKey("bookings.Booking", on_delete=models.SET_NULL, null=True, blank=True,
                                related_name="payments")
    subscription = models.ForeignKey("memberships.Subscription", on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name="payments")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="ETB")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    provider = models.CharField(max_length=20, default="chapa", help_text=_("chapa, or test (local test checkout)"))
    subaccount_id = models.CharField(max_length=64, blank=True,
                                     help_text=_("Chapa subaccount that received the split (the professional)"))
    checkout_url = models.URLField(max_length=500, blank=True)
    provider_reference = models.CharField(max_length=80, blank=True, help_text=_("Chapa reference / ref_id"))
    method = models.CharField(max_length=40, blank=True, help_text=_("e.g. telebirr, cbebirr, card"))
    charge = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"),
                                 help_text=_("Fee charged by Chapa"))
    failure_reason = models.CharField(max_length=255, blank=True)
    raw_response = models.JSONField(default=dict, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["purpose", "status"])]

    def __str__(self):
        return f"{self.tx_ref} · {self.amount} {self.currency} · {self.status}"

    @property
    def description(self):
        if self.booking_id and self.purpose == self.Purpose.BOOKING_FEE:
            return f"Booking fee · {self.booking.reference} – {self.booking.title}"
        if self.booking_id:
            return f"{self.booking.reference} – {self.booking.title}"
        if self.subscription_id:
            return f"{self.subscription.plan.name} membership ({self.subscription.get_billing_cycle_display()})"
        return self.get_purpose_display()
