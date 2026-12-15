import secrets
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy as _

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
    provider = models.CharField(max_length=20, default="chapa", help_text=_("chapa, manual (transfer checked by Degaf), or test"))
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
            return gettext("Booking fee · %(ref)s – %(title)s") % {"ref": self.booking.reference,
                                                                    "title": self.booking.title}
        if self.booking_id:
            return f"{self.booking.reference} – {self.booking.title}"
        if self.subscription_id:
            return gettext("%(plan)s membership (%(cycle)s)") % {
                "plan": gettext(self.subscription.plan.name), "cycle": self.subscription.get_billing_cycle_display()}
        return self.get_purpose_display()


class Provider(models.TextChoices):
    """Banks and wallets customers can pay into by transfer (manual payments)."""

    CBE = "cbe", _("Commercial Bank of Ethiopia (CBE)")
    TELEBIRR = "telebirr", _("telebirr")
    DASHEN = "dashen", _("Dashen Bank")
    BOA = "boa", _("Bank of Abyssinia")
    AWASH = "awash", _("Awash Bank")
    CBEBIRR = "cbebirr", _("CBE Birr")
    MPESA = "mpesa", _("M-PESA")
    ZEMEN = "zemen", _("Zemen Bank")
    AMHARA = "amhara", _("Amhara Bank")
    COOP = "coop", _("Cooperative Bank of Oromia (COOPay)")
    OROMIA = "oromia", _("Oromia Bank")
    BERHAN = "berhan", _("Berhan Bank")
    ABAY = "abay", _("Abay Bank")
    AHADU = "ahadu", _("Ahadu Bank")
    ZAMZAM = "zamzam", _("ZamZam Bank")
    SIINQEE = "siinqee", _("Siinqee Bank")
    OTHER = "other", _("Other bank")


class PaymentAccount(TimeStampedModel):
    """An account customers can pay into by transfer.

    Degaf's own accounts (owner empty, set in the console) receive booking fees and memberships; a
    professional's or agency owner's accounts (set in the app) receive the rest of the job price.
    """

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True,
                              related_name="payment_accounts", help_text=_("Empty: a Degaf account"))
    provider = models.CharField(max_length=20, choices=Provider.choices)
    bank_name = models.CharField(max_length=80, blank=True, help_text=_("Only for “Other bank”"))
    account_name = models.CharField(max_length=120)
    account_number = models.CharField(max_length=40, help_text=_("Account number, or phone number for wallets"))
    instructions = models.CharField(max_length=200, blank=True, help_text=_("Shown to the payer, e.g. a note"))
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "id")

    def __str__(self):
        return f"{self.label} · {self.account_number} ({self.account_name})"

    @property
    def label(self):
        return self.bank_name if self.provider == Provider.OTHER and self.bank_name else self.get_provider_display()

    @property
    def is_platform(self):
        return self.owner_id is None


RECEIPT_EXTENSIONS = {"jpg", "png", "webp", "pdf"}


def receipt_upload_to(instance, filename):
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    if ext not in RECEIPT_EXTENSIONS:
        ext = "pdf" if instance.file_kind == "pdf" else "jpg"
    return f"payments/receipts/{timezone.now():%Y/%m}/{secrets.token_hex(12)}.{ext}"


class ManualPayment(TimeStampedModel):
    """A payment made outside the app (bank transfer, telebirr…) with its proof.

    1. The customer pays one of the payee's accounts and sends the proof (reference, receipt link, SMS,
       screenshot or PDF).
    2. Degaf checks it with the bank / wallet (links.et): real receipt, paid to that account, full amount,
       not used before, made after the booking.
    3. The receiver confirms the money arrived: Degaf staff for booking fees and memberships, the
       professional (or agency owner) for the job price. Only then is the payment applied.
    """

    class Status(models.TextChoices):
        CHECKING = "checking", _("Checking with the bank")
        VERIFIED = "verified", _("Verified – waiting for the receiver")
        REVIEW = "review", _("Needs a manual check")
        FAILED = "failed", _("Check failed")
        CONFIRMED = "confirmed", _("Confirmed")
        REJECTED = "rejected", _("Rejected")

    OPEN_STATUSES = ("checking", "verified", "review")

    purpose = models.CharField(max_length=15, choices=Payment.Purpose.choices)
    booking = models.ForeignKey("bookings.Booking", on_delete=models.CASCADE, null=True, blank=True,
                                related_name="manual_payments")
    subscription = models.ForeignKey("memberships.Subscription", on_delete=models.CASCADE, null=True, blank=True,
                                     related_name="manual_payments")
    payer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="manual_payments")
    payee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                              related_name="manual_payments_received", help_text=_("Empty: paid to Degaf"))
    account = models.ForeignKey(PaymentAccount, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name="manual_payments")
    # The account as it was when the customer paid (accounts can change later).
    provider = models.CharField(max_length=20, choices=Provider.choices)
    account_label = models.CharField(max_length=120, blank=True)
    account_name = models.CharField(max_length=120, blank=True)
    account_number = models.CharField(max_length=40, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2, help_text=_("Amount that had to be paid"))

    # Proof sent by the customer
    reference = models.CharField(max_length=120, blank=True, db_index=True)
    receipt_url = models.URLField(max_length=500, blank=True)
    receipt_file = models.FileField(max_length=255, upload_to=receipt_upload_to, null=True, blank=True)
    file_kind = models.CharField(max_length=10, blank=True, help_text=_("image or pdf"))
    file_hash = models.CharField(max_length=64, blank=True, db_index=True)
    note = models.CharField(max_length=255, blank=True)

    # Automatic check
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.CHECKING, db_index=True)
    checks = models.JSONField(default=list, blank=True)
    verify_source = models.CharField(max_length=30, blank=True)
    verify_request_id = models.CharField(max_length=64, blank=True)
    verify_polled_at = models.DateTimeField(null=True, blank=True)
    verified_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    verified_sender = models.CharField(max_length=120, blank=True)
    verified_receiver = models.CharField(max_length=120, blank=True)
    verified_receiver_account = models.CharField(max_length=60, blank=True)
    verified_reference = models.CharField(max_length=80, blank=True, db_index=True)
    verified_paid_at = models.CharField(max_length=40, blank=True, help_text=_("Payment date on the receipt"))
    verification = models.JSONField(default=dict, blank=True)
    failure_reason = models.CharField(max_length=255, blank=True)

    # Second check: the receiver
    receiver_confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                                              blank=True, related_name="+")
    receiver_confirmed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=255, blank=True)
    payment = models.OneToOneField(Payment, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="manual_payment")

    class Meta:
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["purpose", "status"])]

    def __str__(self):
        return f"#{self.pk} {self.get_purpose_display()} · {self.amount} ETB · {self.status}"

    @property
    def is_open(self):
        return self.status in self.OPEN_STATUSES

    @property
    def to_platform(self):
        return self.payee_id is None

    @property
    def description(self):
        if self.booking_id:
            if self.purpose == Payment.Purpose.BOOKING_FEE:
                return gettext("Booking fee · %(ref)s – %(title)s") % {"ref": self.booking.reference,
                                                                        "title": self.booking.title}
            return f"{self.booking.reference} – {self.booking.title}"
        if self.subscription_id:
            return gettext("%(plan)s membership") % {"plan": gettext(self.subscription.plan.name)}
        return self.get_purpose_display()
