from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import PublicIdModel, TimeStampedModel


class BookingSettings(models.Model):
    """Commission rules (one row, edited in the console → Commission).

    The customer sends a free request; once the professional accepts, the customer pays the
    booking fee online to book them. The rest of the job price is paid straight to the
    professional after the job (cash or Chapa). The fee is not refundable unless turned on below.
    """

    booking_fee_percent = models.DecimalField(
        _("booking fee (% of the job price)"), max_digits=5, decimal_places=2, default=Decimal("5.00"),
        validators=[MinValueValidator(0), MaxValueValidator(50)],
        help_text=_("Paid online by the customer after the professional accepts the request. "
                    "0 turns the fee off: accepting a request then books right away."))
    min_booking_fee = models.DecimalField(_("minimum fee (ETB)"), max_digits=10, decimal_places=2,
                                          default=Decimal("0"), validators=[MinValueValidator(0)])
    max_booking_fee = models.DecimalField(_("maximum fee (ETB)"), max_digits=10, decimal_places=2, null=True,
                                          blank=True, validators=[MinValueValidator(0)],
                                          help_text=_("Leave empty for no maximum."))
    use_plan_rates = models.BooleanField(
        _("use membership rates"), default=False,
        help_text=_("Charge each professional's membership commission instead of the rate above."))
    payment_window_minutes = models.PositiveSmallIntegerField(
        _("time to pay (minutes)"), default=30, validators=[MinValueValidator(5), MaxValueValidator(1440)],
        help_text=_("After the professional accepts, the customer has this long to pay the booking fee."))
    refund_on_worker_cancel = models.BooleanField(
        _("refund when the professional cancels a paid booking"), default=False,
        help_text=_("Off: the booking fee is never refunded (Chapa charges for every transaction)."))
    refund_on_customer_cancel = models.BooleanField(
        _("refund when the customer cancels before the professional sets off"), default=False)
    allow_cash_balance = models.BooleanField(_("customers may pay the rest in cash"), default=True)
    allow_chapa_balance = models.BooleanField(_("customers may pay the rest with Chapa"), default=True)
    allow_manual_payments = models.BooleanField(
        _("customers may pay by bank transfer / telebirr and upload the receipt"), default=True,
        help_text=_("Checked with the bank, then confirmed by whoever received the money: Degaf for booking fees "
                    "and memberships (console → Manual payments), the professional for the job price."))
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")

    CACHE_KEY = "booking-settings"

    class Meta:
        verbose_name = _("commission settings")
        verbose_name_plural = _("commission settings")

    def __str__(self):
        return f"Booking fee {self.booking_fee_percent}%"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)
        cache.delete(self.CACHE_KEY)

    @classmethod
    def load(cls):
        obj = cache.get(cls.CACHE_KEY)
        if obj is None:
            obj, _created = cls.objects.get_or_create(pk=1)
            cache.set(cls.CACHE_KEY, obj, 300)
        return obj


class Booking(PublicIdModel):
    """A job: request → professional accepts → booking fee paid → trip → work → rest paid to the professional."""

    class Status(models.TextChoices):
        PENDING = "pending", _("Requested")
        AWAITING_PAYMENT = "awaiting_payment", _("Accepted · awaiting booking fee")
        ACCEPTED = "accepted", _("Booked")
        ON_THE_WAY = "on_the_way", _("On the way")
        ARRIVED = "arrived", _("Arrived")
        DECLINED = "declined", _("Declined")
        IN_PROGRESS = "in_progress", _("In progress")
        # The professional finished the job; it is completed once the customer has paid the rest.
        PAYMENT_DUE = "payment_due", _("Job done · payment due")
        COMPLETED = "completed", _("Completed")
        CANCELLED = "cancelled", _("Cancelled")
        DISPUTED = "disputed", _("Disputed")

    class FeeStatus(models.TextChoices):
        NONE = "none", _("No fee")
        UNPAID = "unpaid", _("Unpaid")
        PAID = "paid", _("Paid")
        REFUND_DUE = "refund_due", _("Refund due")
        REFUNDED = "refunded", _("Refunded")

    class PayoutStatus(models.TextChoices):
        NONE = "none", _("Not needed")
        DUE = "due", _("Due to the professional")
        PAID = "paid", _("Paid out")
        SPLIT = "split", _("Sent by Chapa split")

    class PaymentMethod(models.TextChoices):
        CASH = "cash", _("Cash")
        TELEBIRR = "telebirr", _("telebirr")
        CBE_BIRR = "cbe_birr", _("CBE Birr")
        CHAPA = "chapa", _("Chapa")
        BANK_TRANSFER = "bank_transfer", _("Bank transfer")

    class PaymentStatus(models.TextChoices):
        UNPAID = "unpaid", _("Unpaid")
        PAID = "paid", _("Paid")
        REFUNDED = "refunded", _("Refunded")

    class CancelledBy(models.TextChoices):
        CUSTOMER = "customer", _("Customer")
        WORKER = "worker", _("Worker")
        ADMIN = "admin", _("Admin")
        SYSTEM = "system", _("System")

    class DisputeReason(models.TextChoices):
        """Why someone tapped "Report a problem" (a reason is required)."""
        NOT_DONE = "not_done", _("The work isn't done or isn't finished")
        POOR_QUALITY = "poor_quality", _("Poor quality work")
        NO_SHOW = "no_show", _("The professional didn't come or was very late")
        PRICE = "price", _("Disagreement about the price")
        NOT_PAID = "not_paid", _("The customer hasn't paid")
        CANT_COME = "cant_come", _("The professional can't come any more")
        DAMAGE = "damage", _("Damage, theft or a safety problem")
        BEHAVIOUR = "behaviour", _("Rude or unprofessional behaviour")
        OTHER = "other", _("Something else")

    class CancelReason(models.TextChoices):
        """Why a request or booking is cancelled or declined (asked in the app; kept in cancellation_reason)."""
        CHANGED_MIND = "changed_mind", _("I changed my mind / don't need it any more")
        FOUND_OTHER = "found_other", _("I found someone else")
        PRO_LATE = "pro_late", _("The professional is late or not answering")
        MISTAKE = "mistake", _("I booked by mistake (wrong time or place)")
        BUSY = "busy", _("I'm busy / not available at that time")
        TOO_FAR = "too_far", _("The place is too far")
        NOT_MY_SERVICE = "not_my_service", _("This isn't a job I do")
        PRICE = "price", _("The price doesn't work")
        OTHER = "other", _("Something else")

    class TripMode(models.TextChoices):
        CAR = "car", _("Driving")
        FOOT = "foot", _("Walking")

    reference = models.CharField(max_length=20, unique=True, editable=False)
    customer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="bookings")
    worker = models.ForeignKey("workers.WorkerProfile", on_delete=models.PROTECT, related_name="bookings")
    agency = models.ForeignKey(
        "agencies.Agency", on_delete=models.SET_NULL, null=True, blank=True, related_name="bookings",
        help_text="Agency the worker belonged to when booked.",
    )
    category = models.ForeignKey("workers.ServiceCategory", on_delete=models.PROTECT, related_name="bookings")

    title = models.CharField(max_length=140)
    description = models.TextField(blank=True)
    city = models.CharField(max_length=80, default="Addis Ababa")
    address = models.CharField(max_length=255)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    location_source = models.CharField(max_length=10, blank=True,
                                       help_text="gps (customer's phone), map (picked) or address (typed)")
    scheduled_date = models.DateField()
    scheduled_time = models.TimeField(null=True, blank=True)
    is_asap = models.BooleanField(_("as soon as possible"), default=False,
                                  help_text=_("The customer asked for the professional to come now."))
    estimated_units = models.DecimalField(
        max_digits=6, decimal_places=2, default=Decimal("1"), help_text="Hours/days depending on price unit"
    )

    price_unit = models.CharField(max_length=5, default="hour")
    unit_rate = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    quoted_price = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    final_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    # Booking fee (Degaf's commission), paid online by the customer when booking.
    commission_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0"))
    commission_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    # What the professional receives directly: job price minus the booking fee.
    worker_earning = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    fee_status = models.CharField(max_length=12, choices=FeeStatus.choices, default=FeeStatus.NONE, db_index=True)
    fee_paid_at = models.DateTimeField(null=True, blank=True)
    fee_refunded_at = models.DateTimeField(null=True, blank=True)
    fee_refund_note = models.CharField(max_length=255, blank=True)
    payout_status = models.CharField(max_length=8, choices=PayoutStatus.choices, default=PayoutStatus.NONE,
                                     db_index=True, help_text="Only for the rest paid online through Degaf.")
    payout_paid_at = models.DateTimeField(null=True, blank=True)
    payout_reference = models.CharField(max_length=80, blank=True)

    payment_method = models.CharField(max_length=15, choices=PaymentMethod.choices, default=PaymentMethod.CASH)
    payment_status = models.CharField(
        max_length=10, choices=PaymentStatus.choices, default=PaymentStatus.UNPAID, db_index=True
    )
    paid_at = models.DateTimeField(null=True, blank=True)

    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    worker_note = models.CharField(max_length=255, blank=True)
    cancellation_reason = models.CharField(max_length=255, blank=True)
    cancelled_by = models.CharField(max_length=10, choices=CancelledBy.choices, blank=True)
    # "Report a problem": who reported it, what kind of problem and what happened (both are required).
    dispute_reason = models.CharField(max_length=20, choices=DisputeReason.choices, blank=True)
    dispute_details = models.TextField(blank=True, max_length=1000)
    disputed_by = models.CharField(max_length=10, choices=CancelledBy.choices, blank=True)

    accepted_at = models.DateTimeField(null=True, blank=True)
    on_the_way_at = models.DateTimeField(null=True, blank=True)
    arrived_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    work_done_at = models.DateTimeField(null=True, blank=True,
                                        help_text="When the professional marked the job as done.")
    completed_at = models.DateTimeField(null=True, blank=True,
                                        help_text="When the booking was completed: the job is done and fully paid.")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    disputed_at = models.DateTimeField(null=True, blank=True)

    # Live position of the professional while travelling to the job (shared with the customer).
    worker_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    worker_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    worker_heading = models.FloatField(null=True, blank=True)
    worker_speed = models.FloatField(null=True, blank=True, help_text="m/s")
    worker_accuracy = models.FloatField(null=True, blank=True, help_text="metres")
    worker_location_at = models.DateTimeField(null=True, blank=True)
    # How the professional travels to the job (chosen on the directions screen); used for the customer's ETA.
    trip_mode = models.CharField(max_length=4, choices=TripMode.choices, blank=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["worker", "status"]),
            models.Index(fields=["customer", "status"]),
        ]

    def __str__(self):
        return f"{self.reference} – {self.title}"

    def save(self, *args, **kwargs):
        if not self.reference:
            from django.utils import timezone

            year = timezone.now().year
            last = Booking.objects.filter(reference__startswith=f"DG-{year}-").order_by("-reference").first()
            seq = int(last.reference.rsplit("-", 1)[1]) + 1 if last else 1
            self.reference = f"DG-{year}-{seq:06d}"
        super().save(*args, **kwargs)

    ACTIVE_STATUSES = ("pending", "awaiting_payment", "accepted", "on_the_way", "arrived", "in_progress", "payment_due")
    CANCELLABLE_STATUSES = ("pending", "awaiting_payment", "accepted", "on_the_way", "arrived")
    # After the booking fee is paid the professional is booked: only the customer (or Degaf) can cancel.
    BOOKED_STATUSES = ("accepted", "on_the_way", "arrived")
    TRIP_STATUSES = ("on_the_way", "arrived")
    CONTACT_STATUSES = ("accepted", "on_the_way", "arrived", "in_progress", "payment_due", "completed", "disputed")
    # The professional sees the exact job place (map, navigation) from the request on, to decide and plan the
    # trip; phone numbers still wait for the booking fee (CONTACT_STATUSES).
    LOCATION_STATUSES = ("pending", "awaiting_payment") + CONTACT_STATUSES
    # The professional has finished the work (the customer may rate them).
    WORK_DONE_STATUSES = ("payment_due", "completed")

    @property
    def is_active(self):
        return self.status in self.ACTIVE_STATUSES

    @property
    def amount_due(self):
        return self.final_price if self.final_price is not None else self.quoted_price

    @property
    def balance_due(self):
        """What the customer still pays the professional: job price minus a paid booking fee."""
        amount = self.amount_due or Decimal("0")
        if self.fee_status == self.FeeStatus.PAID:
            amount -= self.commission_amount
        return max(amount, Decimal("0"))

    @property
    def is_tracking(self):
        return self.status in self.TRIP_STATUSES

    @property
    def is_fully_paid(self):
        return self.payment_status == self.PaymentStatus.PAID or self.balance_due <= 0


class BookingEvent(TimeStampedModel):
    """Audit trail of every status change on a booking."""

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="events")
    from_status = models.CharField(max_length=20, blank=True)
    to_status = models.CharField(max_length=20)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ("created_at",)

    def __str__(self):
        return f"{self.booking.reference}: {self.from_status} → {self.to_status}"


class TrackPoint(models.Model):
    """One position of the professional on the way to a job (drawn as a trail on the customer's map)."""

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name="track_points")
    latitude = models.DecimalField(max_digits=9, decimal_places=6)
    longitude = models.DecimalField(max_digits=9, decimal_places=6)
    heading = models.FloatField(null=True, blank=True)
    speed = models.FloatField(null=True, blank=True)
    accuracy = models.FloatField(null=True, blank=True)
    recorded_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("recorded_at",)
        indexes = [models.Index(fields=["booking", "recorded_at"])]
