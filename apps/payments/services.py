"""Payment flows: start a Chapa checkout, confirm it, and apply the result."""
import logging
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.bookings.models import Booking
from apps.memberships.models import Subscription
from apps.notifications.services import money, notify, word

from . import chapa
from .models import Payment

logger = logging.getLogger(__name__)


def _base_url(request=None):
    """Public address of this server: the one the request came in on (works with ngrok), else SITE_URL."""
    if request is not None:
        return request.build_absolute_uri("/").rstrip("/")
    return settings.SITE_URL


def public_url(request=None):
    return _base_url(request)


def _urls(payment, app=False, request=None):
    base = _base_url(request)
    callback = base + reverse("chapa-webhook")
    ret = base + reverse("payment-return", args=[payment.tx_ref])
    if app:
        ret += "?app=1"
    return callback, ret


def test_mode():
    """Local test checkout: only on DEBUG servers without Chapa keys."""
    return settings.DEBUG and getattr(settings, "CHAPA_TEST_MODE", False) and not chapa.is_configured()


def _start(payment, title, description, app, request=None, subaccount=None):
    if test_mode():
        payment.provider = "test"
        url = _base_url(request) + reverse("payment-test-checkout", args=[payment.tx_ref])
        payment.checkout_url = url + ("?app=1" if app else "")
        payment.save(update_fields=["provider", "checkout_url", "updated_at"])
        return payment
    callback, ret = _urls(payment, app, request)
    try:
        url, raw = chapa.initialize(tx_ref=payment.tx_ref, amount=payment.amount, user=payment.user,
                                    callback_url=callback, return_url=ret, title=title, description=description,
                                    subaccount=subaccount)
    except chapa.ChapaError as exc:
        if subaccount:
            # The split was refused (e.g. an outdated payout account): take the payment anyway and
            # pay the professional out manually (shown as "payout due" in the console).
            logger.warning("Split payment refused for %s: %s", payment.tx_ref, exc)
            payment.subaccount_id = ""
            payment.save(update_fields=["subaccount_id", "updated_at"])
            return _start(payment, title, description, app, request)
        payment.status = Payment.Status.FAILED
        payment.failure_reason = str(exc)[:255]
        payment.save(update_fields=["status", "failure_reason", "updated_at"])
        raise ValidationError(str(exc))
    payment.checkout_url = url
    payment.raw_response = {"initialize": raw}
    payment.save(update_fields=["checkout_url", "raw_response", "updated_at"])
    return payment


def _no_open_transfer(purpose, booking=None, subscription=None):
    """Stop a double payment: a bank transfer for the same thing is still waiting to be checked."""
    from .models import ManualPayment

    if ManualPayment.objects.filter(purpose=purpose, booking=booking, subscription=subscription,
                                    status__in=ManualPayment.OPEN_STATUSES).exists():
        raise ValidationError(gettext("Your bank transfer for this is still being checked. "
                              "Please wait for the result before paying again."))


def checkout_booking_fee(booking, user, app=False, request=None):
    """Pay the booking fee after the professional accepted: booked as soon as Chapa confirms the payment."""
    if user != booking.customer:
        raise PermissionDenied(gettext("Only the customer can pay the booking fee."))
    if booking.status == Booking.Status.PENDING:
        raise ValidationError(gettext("You can pay once the professional accepts your request."))
    if booking.status != Booking.Status.AWAITING_PAYMENT or booking.fee_status != Booking.FeeStatus.UNPAID:
        raise ValidationError(gettext("This booking doesn't need a booking fee payment."))
    if booking.commission_amount <= 0:
        raise ValidationError(gettext("This booking has no booking fee."))
    _no_open_transfer(Payment.Purpose.BOOKING_FEE, booking=booking)
    payment = Payment.objects.create(user=user, purpose=Payment.Purpose.BOOKING_FEE, booking=booking,
                                     amount=booking.commission_amount)
    return _start(payment, "Degaf booking", f"Booking fee {booking.reference}", app, request)


def payee_subaccount(booking):
    """Chapa subaccount that receives the rest of the job price: the agency for team jobs, else the professional."""
    if booking.agency_id and booking.agency.chapa_subaccount_id:
        return booking.agency.chapa_subaccount_id
    return booking.worker.chapa_subaccount_id or ""


def checkout_booking(booking, user, app=False, request=None):
    """Pay the rest of the job price online after the job is done."""
    from apps.bookings.models import BookingSettings

    if user != booking.customer:
        raise PermissionDenied(gettext("Only the customer can pay for this booking."))
    if booking.status not in (Booking.Status.PAYMENT_DUE, Booking.Status.COMPLETED):
        raise ValidationError(gettext("You can pay once the professional marks the job as done."))
    if booking.payment_status == Booking.PaymentStatus.PAID:
        raise ValidationError(gettext("This booking is already paid."))
    if not BookingSettings.load().allow_chapa_balance:
        raise ValidationError(gettext("Online payment of the rest is turned off. Please pay the professional in cash."))
    _no_open_transfer(Payment.Purpose.BOOKING, booking=booking)
    amount = booking.balance_due
    if amount <= 0:
        raise ValidationError(gettext("Nothing left to pay."))
    subaccount = payee_subaccount(booking)
    payment = Payment.objects.create(user=user, purpose=Payment.Purpose.BOOKING, booking=booking, amount=amount,
                                     subaccount_id=subaccount)
    return _start(payment, "Degaf booking", f"{booking.reference} {booking.category.name}", app, request,
                  subaccount=subaccount or None)


def checkout_subscription(subscription, user, app=False, request=None):
    if subscription.user_id != user.id:
        raise PermissionDenied(gettext("This membership belongs to another account."))
    if subscription.status != Subscription.Status.PENDING_PAYMENT:
        raise ValidationError(gettext("This membership is not waiting for payment."))
    if subscription.amount <= 0:
        raise ValidationError(gettext("Free plans don't need payment."))
    _no_open_transfer(Payment.Purpose.SUBSCRIPTION, subscription=subscription)
    payment = Payment.objects.create(user=user, purpose=Payment.Purpose.SUBSCRIPTION, subscription=subscription,
                                     amount=subscription.amount)
    return _start(payment, "Degaf membership", f"{subscription.plan.name} {subscription.billing_cycle}", app, request)


@transaction.atomic
def confirm(payment):
    """Ask Chapa for the real status and apply it. Safe to call many times."""
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.status == Payment.Status.SUCCESS or payment.provider == "test":
        return payment  # test payments change only on the test checkout page
    result = chapa.verify(payment.tx_ref)
    data = result.get("data") or {}
    payment.raw_response = {**(payment.raw_response or {}), "verify": result}
    payment.verified_at = timezone.now()
    chapa_status = (data.get("status") or "").lower()

    if result.get("status") == "success" and chapa_status == "success":
        paid_amount = Decimal(str(data.get("amount") or payment.amount))
        if paid_amount + Decimal("0.01") < payment.amount:
            payment.status = Payment.Status.FAILED
            payment.failure_reason = f"Amount mismatch: paid {paid_amount}, expected {payment.amount}"
        else:
            payment.status = Payment.Status.SUCCESS
            payment.paid_at = timezone.now()
            payment.method = str(data.get("method") or data.get("payment_method") or "")[:40]
            payment.provider_reference = str(data.get("reference") or data.get("ref_id") or "")[:80]
            payment.charge = Decimal(str(data.get("charge") or 0))
            payment.save()
            _apply_success(payment)
            return payment
    elif chapa_status in ("failed", "cancelled"):
        payment.status = Payment.Status.FAILED if chapa_status == "failed" else Payment.Status.CANCELLED
        payment.failure_reason = str(result.get("message") or chapa_status)[:255]
    payment.save()
    return payment


@transaction.atomic
def complete_test_payment(payment, paid=True):
    """Local test checkout (DEBUG without Chapa keys): pay or cancel without real money."""
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    if payment.provider != "test" or payment.status != Payment.Status.PENDING:
        return payment
    if paid:
        payment.status = Payment.Status.SUCCESS
        payment.paid_at = timezone.now()
        payment.method = "test"
        payment.provider_reference = f"TEST-{payment.tx_ref}"
        payment.save()
        _apply_success(payment)
    else:
        payment.status = Payment.Status.CANCELLED
        payment.failure_reason = "Cancelled on the test checkout"
        payment.save()
    return payment


def _apply_success(payment):
    if payment.purpose == Payment.Purpose.BOOKING_FEE and payment.booking_id:
        from apps.bookings.services import fee_paid, try_refund

        booking = fee_paid(payment.booking, payment)
        if booking.fee_status == Booking.FeeStatus.REFUND_DUE:
            transaction.on_commit(lambda: try_refund(booking))
        return
    if payment.booking_id:
        booking = Booking.objects.select_for_update().get(pk=payment.booking_id)
        if booking.payment_status != Booking.PaymentStatus.PAID:
            from apps.bookings.models import BookingEvent

            booking.payment_status = Booking.PaymentStatus.PAID
            booking.payment_method = Booking.PaymentMethod.CHAPA
            booking.paid_at = payment.paid_at
            # With a split, Chapa sends the money straight to the professional; otherwise Degaf pays it out.
            booking.payout_status = Booking.PayoutStatus.SPLIT if payment.subaccount_id else Booking.PayoutStatus.DUE
            booking.save(update_fields=["payment_status", "payment_method", "paid_at", "payout_status", "updated_at"])
            BookingEvent.objects.create(booking=booking, from_status=booking.status, to_status=booking.status,
                                        actor=payment.user, note=f"Paid online via Chapa ({payment.tx_ref})")
            from apps.bookings.services import complete_if_paid

            completed = complete_if_paid(booking, payment.user)  # job done + fully paid → completed
            params = {"customer": booking.customer.full_name, "amount": money(payment.amount), "ref": booking.reference}
            notify(booking.worker.user, "Payment received",
                   "%(customer)s paid %(amount)s for %(ref)s. The booking is completed." if completed
                   else "%(customer)s paid %(amount)s for %(ref)s.",
                   kind="booking", data={"booking_id": booking.id}, params=params)
            notify(booking.customer, "Payment successful",
                   "Your payment for %(ref)s was received. The booking is completed – please rate your professional."
                   if completed else "Your payment for %(ref)s was received.",
                   kind="booking", data={"booking_id": booking.id}, params=params)
    elif payment.subscription_id:
        sub = payment.subscription
        if sub.status != Subscription.Status.ACTIVE:
            sub.activate(payment_method="manual" if payment.provider == "manual" else "chapa")
            notify(sub.user, "Membership activated", "Your %(plan)s membership is now active.",
                   kind="membership", data={"subscription_id": sub.id}, params={"plan": word(sub.plan.name)})
