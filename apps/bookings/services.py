"""Booking lifecycle: every status change goes through `transition()`.

With a booking fee (the normal case):
    pending (free request) --(professional accepts, shares where they are)--> awaiting_payment
    --(customer pays the booking fee online)--> accepted ("Booked") --> on_the_way --> arrived
    --> in_progress --> completed --(rest paid: cash to the professional, or Chapa)--> paid
With a 0% fee, accepting books straight away: pending --> accepted --> ...

"Job done" (complete) --> payment_due while the customer still owes the rest of the price; the booking only
becomes completed once that is paid (cash confirmed by the professional, or Chapa). Nothing left to pay → completed.

The customer only pays once the professional has said yes, so the fee is not refunded by default
(Chapa charges for every transaction). Console → Commission can turn refunds on.
"""
import logging
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.memberships.models import active_plan_for
from apps.notifications.services import money, notify, when, word
from apps.workers.services import refresh_worker_stats

from .models import Booking, BookingEvent, BookingSettings, TrackPoint
from .texts import english

logger = logging.getLogger(__name__)

S = Booking.Status
F = Booking.FeeStatus
CENTS = Decimal("0.01")

# Allowed transitions: (from, to) -> who may perform it
TRANSITIONS = {
    (S.PENDING, S.ACCEPTED): "worker",  # becomes awaiting_payment while a booking fee is due
    (S.PENDING, S.DECLINED): "worker",
    (S.PENDING, S.CANCELLED): "either",
    (S.AWAITING_PAYMENT, S.CANCELLED): "either",
    (S.ACCEPTED, S.DECLINED): "worker",  # only when no booking fee was charged (see transition)
    (S.ACCEPTED, S.ON_THE_WAY): "worker",
    (S.ACCEPTED, S.IN_PROGRESS): "worker",
    (S.ACCEPTED, S.CANCELLED): "either",
    (S.ON_THE_WAY, S.ARRIVED): "worker",
    (S.ON_THE_WAY, S.IN_PROGRESS): "worker",
    (S.ON_THE_WAY, S.CANCELLED): "either",
    (S.ARRIVED, S.IN_PROGRESS): "worker",
    (S.ARRIVED, S.CANCELLED): "either",
    (S.IN_PROGRESS, S.COMPLETED): "worker",  # becomes payment_due while the rest of the price is unpaid
    (S.IN_PROGRESS, S.DISPUTED): "customer",
    (S.PAYMENT_DUE, S.DISPUTED): "either",  # e.g. bad work, or the customer won't pay
    (S.COMPLETED, S.DISPUTED): "customer",
    # Booked but not started: "Report a problem" (the professional can't come, no-show…); support decides.
    (S.ACCEPTED, S.DISPUTED): "either",
    (S.ON_THE_WAY, S.DISPUTED): "either",
    (S.ARRIVED, S.DISPUTED): "either",
}

PAID_LOCK_MESSAGE = ("The customer has paid the booking fee, so this booking can't be cancelled by the professional. "
                     "If you can't come, use “Report a problem” and Degaf support will help.")


def clean_cancel_reason(reason, details):
    """A cancellation needs a reason (and an explanation for "Something else"). Returns the text to keep."""
    details = " ".join((details or "").split())[:200]
    if reason and reason not in Booking.CancelReason.values:
        raise ValidationError({"reason": gettext("Choose a reason from the list.")})
    if not reason:
        if not details:
            raise ValidationError({"reason": gettext("Tell us why you're cancelling.")})
        return details  # older app versions send only a note
    if reason == Booking.CancelReason.OTHER and len(details) < 5:
        raise ValidationError({"note": gettext("Please explain in a few words.")})
    label = english(Booking.CancelReason(reason).label)  # saved in English, shown in each reader's language
    return f"{label}: {details}" if details and reason != Booking.CancelReason.OTHER else (details or label)

DISPUTE_MIN_DETAILS = 10  # "Report a problem" needs a reason and a short explanation


def _role(booking, user):
    if user == booking.customer:
        return "customer"
    if booking.worker.user_id == user.id:
        return "worker"
    if user.is_staff:
        return "admin"
    return None


def calculate_quote(worker, units):
    units = Decimal(str(units or 1))
    return (worker.rate * units).quantize(CENTS, rounding=ROUND_HALF_UP)


def fee_for(worker, category, amount):
    """Booking fee for a job: (percent, fee). Service override → membership rate (if enabled) → default."""
    cfg = BookingSettings.load()
    amount = Decimal(str(amount or 0))
    if category is not None and category.booking_fee_percent is not None:
        percent = category.booking_fee_percent
    elif cfg.use_plan_rates:
        plan = active_plan_for(worker.user)
        percent = plan.commission_percent if plan else cfg.booking_fee_percent
    else:
        percent = cfg.booking_fee_percent
    percent = Decimal(str(percent))
    if percent <= 0 or amount <= 0:
        return percent, Decimal("0.00")
    fee = (amount * percent / 100).quantize(CENTS, rounding=ROUND_HALF_UP)
    fee = max(fee, cfg.min_booking_fee)
    if cfg.max_booking_fee is not None:
        fee = min(fee, cfg.max_booking_fee)
    return percent, min(fee, amount)


def quote(worker, category, units):
    """Price summary shown before booking."""
    cfg = BookingSettings.load()
    price = calculate_quote(worker, units)
    percent, fee = fee_for(worker, category, price)
    return {
        "quoted_price": price, "fee_percent": percent, "booking_fee": fee, "balance": price - fee,
        # The fee is paid after the professional accepts the request.
        "pay_to_book": fee > 0, "fee_after_accept": True, "payment_window_minutes": cfg.payment_window_minutes,
        "refund_on_worker_cancel": cfg.refund_on_worker_cancel,
        "refund_on_customer_cancel": cfg.refund_on_customer_cancel,
        "allow_cash_balance": cfg.allow_cash_balance, "allow_chapa_balance": cfg.allow_chapa_balance,
    }


def apply_commission(booking):
    """On completion: the professional gets the job price minus the booking fee the customer paid."""
    amount = booking.amount_due or Decimal("0")
    fee = booking.commission_amount if booking.fee_status == F.PAID else Decimal("0")
    booking.worker_earning = max(amount - fee, Decimal("0"))


def _notify_new_request(booking):
    worker, customer = booking.worker, booking.customer
    params = {"customer": customer.full_name, "pro": worker.user.full_name, "title": booking.title, "when": when(booking)}
    notify(worker.user, "New job request", "%(customer)s needs “%(title)s” (%(when)s). Accept to let them book you.",
           kind="booking", data={"booking_id": booking.id}, params=params)
    if booking.agency_id:
        notify(booking.agency.owner, "New request for your team", "%(pro)s: “%(title)s” (%(when)s).", kind="booking",
               data={"booking_id": booking.id}, params=params)


def _notify_booked(booking):
    worker, customer = booking.worker, booking.customer
    params = {"customer": customer.full_name, "pro": worker.user.full_name, "title": booking.title, "when": when(booking)}
    notify(worker.user, "You're booked",
           "%(customer)s paid the booking fee for “%(title)s” (%(when)s). You can now see the exact place and call them.",
           kind="booking", data={"booking_id": booking.id}, params=params)
    notify(customer, "Booking confirmed", "%(pro)s is booked for “%(title)s”. You can call them now.",
           kind="booking", data={"booking_id": booking.id}, params=params)
    if booking.agency_id:
        notify(booking.agency.owner, "New booking for your team", "%(pro)s: “%(title)s” (%(when)s).", kind="booking",
               data={"booking_id": booking.id}, params=params)


@transaction.atomic
def create_booking(customer, worker, **data):
    if not customer.is_customer:
        raise PermissionDenied(gettext("Only customer accounts can book workers."))
    if worker.user_id == customer.id:
        raise ValidationError(gettext("You cannot book yourself."))
    if not worker.is_available:
        raise ValidationError(gettext("This professional is not accepting new bookings right now."))
    units = data.get("estimated_units") or Decimal("1")
    price = calculate_quote(worker, units)
    percent, fee = fee_for(worker, data.get("category"), price)
    if data.get("payment_method") not in ("cash", "chapa"):
        data.pop("payment_method", None)  # the rest is paid in cash (default) or with Chapa
    # Every booking starts as a free request; the fee is paid after the professional accepts.
    booking = Booking.objects.create(
        customer=customer, worker=worker, agency=worker.agency, price_unit=worker.price_unit,
        unit_rate=worker.rate, quoted_price=price, commission_percent=percent, commission_amount=fee,
        worker_earning=price - fee, fee_status=F.UNPAID if fee > 0 else F.NONE, status=S.PENDING, **data,
    )
    BookingEvent.objects.create(booking=booking, to_status=S.PENDING, actor=customer, note="Request sent")
    _notify_new_request(booking)
    refresh_worker_stats(worker)
    return booking


@transaction.atomic
def fee_paid(booking, payment):
    """Chapa confirmed the booking fee: the booking is confirmed and both sides get each other's details."""
    booking = Booking.objects.select_for_update(of=("self",)).select_related(
        "worker__user", "customer", "agency").get(pk=booking.pk)
    if booking.fee_status == F.PAID:
        return booking
    now = timezone.now()
    from_status = booking.status
    booking.fee_status = F.PAID
    booking.fee_paid_at = payment.paid_at or now
    # A payment that lands just after the time ran out still books the professional who accepted.
    revived = (booking.status == S.CANCELLED and booking.cancelled_by == Booking.CancelledBy.SYSTEM
               and booking.accepted_at is not None)
    if booking.status == S.AWAITING_PAYMENT or revived:
        booking.status = S.ACCEPTED
        booking.accepted_at = booking.accepted_at or now
        booking.cancelled_at = None
        booking.cancelled_by = ""
        booking.cancellation_reason = ""
        booking.save()
        BookingEvent.objects.create(booking=booking, from_status=from_status, to_status=S.ACCEPTED,
                                    actor=payment.user, note=f"Booking fee paid ({payment.amount} ETB) – booked")
        _notify_booked(booking)
        refresh_worker_stats(booking.worker)
    else:
        # Paid after the customer cancelled: give the money back.
        booking.fee_status = F.REFUND_DUE
        booking.fee_refund_note = "Paid after the booking was cancelled"
        booking.save()
        BookingEvent.objects.create(booking=booking, from_status=from_status, to_status=booking.status,
                                    actor=payment.user, note="Booking fee paid after cancellation – refund due")
    return booking


ASAP_REQUEST_MINUTES = 60  # a "come now" request nobody answered is closed after an hour


def payment_deadline(booking):
    """When the customer must have paid the booking fee (counted from the professional's acceptance)."""
    start = booking.accepted_at or booking.created_at
    return start + timedelta(minutes=BookingSettings.load().payment_window_minutes)


def _expire(booking, reason, event_note, now):
    from_status = booking.status
    booking.status = S.CANCELLED
    booking.cancelled_at = now
    booking.cancelled_by = Booking.CancelledBy.SYSTEM
    booking.cancellation_reason = reason
    booking.save(update_fields=["status", "cancelled_at", "cancelled_by", "cancellation_reason", "updated_at"])
    BookingEvent.objects.create(booking=booking, from_status=from_status, to_status=S.CANCELLED, note=event_note)


def expire_unpaid(force=False):
    """Close accepted requests whose booking fee wasn't paid in time, and requests nobody answered.

    Runs at most once a minute (called when bookings are listed).
    """
    if not force and not cache.add("bookings:expire-unpaid", 1, 60):
        return 0
    from apps.payments.models import Payment

    cfg = BookingSettings.load()
    now = timezone.now()
    deadline = now - timedelta(minutes=cfg.payment_window_minutes)
    recent_attempt = Payment.objects.filter(purpose=Payment.Purpose.BOOKING_FEE, status=Payment.Status.PENDING,
                                            created_at__gte=now - timedelta(minutes=15)).values("booking_id")
    from apps.payments.manual import open_fee_booking_ids

    unpaid = (Booking.objects.filter(status=S.AWAITING_PAYMENT)
              .filter(Q(accepted_at__lt=deadline) | Q(accepted_at__isnull=True, created_at__lt=deadline))
              .exclude(id__in=recent_attempt)
              .exclude(id__in=open_fee_booking_ids())  # a transfer is being checked: don't close the booking
              .select_related("customer", "worker__user"))
    count = 0
    for booking in unpaid:
        _expire(booking, "The booking fee was not paid in time.", "Booking fee not paid in time", now)
        params = {"customer": booking.customer.full_name, "title": booking.title}
        notify(booking.customer, "Request expired",
               "The booking fee for “%(title)s” wasn't paid in time, so the request was closed.",
               kind="booking", data={"booking_id": booking.id}, params=params)
        notify(booking.worker.user, "Customer didn't confirm",
               "%(customer)s didn't pay the booking fee for “%(title)s”. You're free to take other jobs.",
               kind="booking", data={"booking_id": booking.id}, params=params)
        count += 1
    # Requests the professional never answered: "come now" after an hour, others once their day has passed.
    unanswered = Booking.objects.filter(status=S.PENDING).filter(
        Q(is_asap=True, created_at__lt=now - timedelta(minutes=ASAP_REQUEST_MINUTES))
        | Q(scheduled_date__lt=timezone.localdate())).select_related("customer", "worker__user")
    for booking in unanswered:
        _expire(booking, "The professional didn't answer in time.", "No answer from the professional", now)
        notify(booking.customer, "No answer yet",
               "%(pro)s didn't answer your request for “%(title)s”. Try another professional nearby.",
               kind="booking", data={"booking_id": booking.id},
               params={"pro": booking.worker.user.full_name, "title": booking.title})
        count += 1
    return count


def _refund_allowed(booking, role, from_status):
    """Is a paid booking fee given back when this person cancels? Off by default (see Commission settings)."""
    if booking.fee_status != F.PAID:
        return False
    cfg = BookingSettings.load()
    if role == "worker":
        return cfg.refund_on_worker_cancel
    if role == "customer":
        return cfg.refund_on_customer_cancel and from_status == S.ACCEPTED
    return False  # staff refund by hand from the console when they decide to


def try_refund(booking, actor=None):
    """Refund a booking fee marked 'refund due' through Chapa when possible; otherwise it waits for staff."""
    from apps.payments import chapa
    from apps.payments.models import Payment

    booking.refresh_from_db()
    if booking.fee_status != F.REFUND_DUE:
        return booking
    payment = booking.payments.filter(purpose=Payment.Purpose.BOOKING_FEE, status=Payment.Status.SUCCESS).first()
    if payment is None:
        return booking
    note = ""
    if payment.provider == "test":
        note = "Test payment refunded"
    elif payment.provider == "manual":
        return booking  # paid by bank transfer: staff send it back by hand (console → Refund due)
    elif chapa.is_configured():
        try:
            chapa.refund(payment.tx_ref, payment.amount, reason=f"Degaf booking {booking.reference} cancelled")
            note = f"Refunded through Chapa ({payment.tx_ref})"
        except chapa.ChapaError as exc:
            logger.warning("Chapa refund failed for %s: %s", payment.tx_ref, exc)
            booking.fee_refund_note = f"Automatic refund failed: {exc}"[:255]
            booking.save(update_fields=["fee_refund_note", "updated_at"])
            return booking
    else:
        return booking
    mark_fee_refunded(booking, actor, note)
    return booking


def mark_fee_refunded(booking, actor=None, note=""):
    booking.fee_status = F.REFUNDED
    booking.fee_refunded_at = timezone.now()
    booking.fee_refund_note = (note or "Refunded")[:255]
    booking.save(update_fields=["fee_status", "fee_refunded_at", "fee_refund_note", "updated_at"])
    BookingEvent.objects.create(booking=booking, from_status=booking.status, to_status=booking.status,
                                actor=actor, note=f"Booking fee refunded ({booking.commission_amount} ETB)")
    notify(booking.customer, "Booking fee refunded", "%(amount)s for %(ref)s is on its way back to you.",
           kind="booking", data={"booking_id": booking.id},
           params={"amount": money(booking.commission_amount), "ref": booking.reference})
    return booking


def _set_worker_position(booking, location, now):
    lat, lng = location.get("latitude"), location.get("longitude")
    if lat is None or lng is None:
        return
    booking.worker_latitude = Decimal(str(round(float(lat), 6)))
    booking.worker_longitude = Decimal(str(round(float(lng), 6)))
    booking.worker_accuracy = location.get("accuracy")
    booking.worker_heading = location.get("heading")
    booking.worker_speed = location.get("speed")
    booking.worker_location_at = now


def clean_dispute(reason, details):
    """'Report a problem' must say what went wrong: a reason from the list and a few words about it."""
    details = " ".join(str(details or "").split())
    if reason not in Booking.DisputeReason.values:
        raise ValidationError({"reason": [gettext("Choose what went wrong.")]})
    if len(details) < DISPUTE_MIN_DETAILS:
        raise ValidationError({"details": [gettext("Explain what happened (at least %(n)s characters).") % {"n": DISPUTE_MIN_DETAILS}]})
    return reason, details[:1000]


@transaction.atomic
def transition(booking, user, to_status, note="", final_price=None, location=None, reason=""):
    """Change a booking's status.

    `location` (the professional's phone position) can come with an accept. A dispute ("Report a problem")
    needs a `reason` from Booking.DisputeReason and an explanation in `note`.
    """
    booking = Booking.objects.select_for_update().select_related("worker__user", "customer").get(pk=booking.pk)
    role = _role(booking, user)
    if role is None:
        raise PermissionDenied(gettext("You are not part of this booking."))
    allowed = TRANSITIONS.get((booking.status, to_status))
    if allowed is None:
        raise ValidationError(gettext("This booking can't be changed that way any more. Pull down to refresh it."))
    if allowed != "either" and role not in (allowed, "admin"):
        raise PermissionDenied(gettext("Only the professional can do this.") if allowed == "worker" else
                               gettext("Only the customer can do this.") if allowed == "customer" else
                               gettext("You can't do this on this booking."))

    now = timezone.now()
    from_status = booking.status
    if (role == "worker" and to_status in (S.CANCELLED, S.DECLINED) and from_status in Booking.BOOKED_STATUSES
            and booking.fee_status != F.NONE):
        raise ValidationError(PAID_LOCK_MESSAGE)
    if to_status == S.CANCELLED and role in ("customer", "worker"):
        note = clean_cancel_reason(reason, note)
    elif to_status == S.DECLINED and reason:
        note = clean_cancel_reason(reason, note)
    if to_status == S.DISPUTED:
        reason, details = clean_dispute(reason or Booking.DisputeReason.OTHER, note)
        booking.dispute_reason = reason
        booking.dispute_details = details
        booking.disputed_by = role if role in ("customer", "worker") else Booking.CancelledBy.ADMIN
        booking.disputed_at = now
        note = f"{english(Booking.DisputeReason(reason).label)}: {details}"

    if to_status == S.ACCEPTED:
        plan = active_plan_for(booking.worker.user)
        limit = plan.max_active_bookings if plan else 3
        active = Booking.objects.filter(
            worker=booking.worker,
            status__in=[S.AWAITING_PAYMENT, S.ACCEPTED, S.ON_THE_WAY, S.ARRIVED, S.IN_PROGRESS]).count()
        if limit and active >= limit:
            raise ValidationError(
                gettext("Your plan allows %(n)s active jobs at a time. Complete a job or upgrade your membership.")
                % {"n": limit}
            )
        booking.accepted_at = now
        if final_price is not None:
            booking.quoted_price = final_price
        if booking.fee_status == F.UNPAID and booking.commission_amount > 0:
            to_status = S.AWAITING_PAYMENT  # the customer now pays the booking fee to book
        if location and role == "worker":
            _set_worker_position(booking, location, now)
    elif to_status == S.ON_THE_WAY:
        booking.on_the_way_at = now
    elif to_status == S.ARRIVED:
        booking.arrived_at = now
    elif to_status == S.IN_PROGRESS:
        booking.started_at = now
    elif to_status == S.COMPLETED:
        booking.work_done_at = now
        booking.final_price = final_price if final_price is not None else booking.quoted_price
        apply_commission(booking)
        if booking.is_fully_paid:
            booking.completed_at = now
        else:
            to_status = S.PAYMENT_DUE  # completed only once the customer has paid the rest
    elif to_status == S.CANCELLED:
        booking.cancelled_at = now
        booking.cancelled_by = role if role != "admin" else Booking.CancelledBy.ADMIN
        booking.cancellation_reason = note
    if to_status in (S.DECLINED, S.ACCEPTED, S.AWAITING_PAYMENT) and note:
        booking.worker_note = note
    if to_status in (S.CANCELLED, S.DECLINED) and _refund_allowed(booking, role, from_status):
        booking.fee_status = F.REFUND_DUE
        booking.fee_refund_note = "Cancelled by the professional" if role == "worker" else (
            "Cancelled by the customer" if role == "customer" else "Cancelled by Degaf")

    booking.status = to_status
    booking.save()
    BookingEvent.objects.create(booking=booking, from_status=from_status, to_status=to_status, actor=user,
                                note=note[:255])

    other = booking.customer if role == "worker" else booking.worker.user
    who = booking.worker.user.full_name
    if role == "admin":
        other = None  # staff changes are announced to both below
    window = BookingSettings.load().payment_window_minutes
    refunded = booking.fee_status == F.REFUND_DUE
    # English templates; notify() writes them in each reader's language.
    messages = {
        S.ACCEPTED: ("Booking accepted", "%(who)s accepted “%(title)s”."),
        S.AWAITING_PAYMENT: ("Request accepted – book now",
                             "%(who)s accepted “%(title)s”. Pay the %(fee)s booking fee within %(minutes)s minutes "
                             "to book them."),
        S.ON_THE_WAY: ("On the way", "%(who)s is on the way to you. Follow them live in the app."),
        S.ARRIVED: ("Your professional has arrived", "%(who)s has arrived for “%(title)s”."),
        S.DECLINED: ("Booking declined", "%(who)s can't take “%(title)s”. Your booking fee will be refunded."
                     if refunded else "%(who)s can't take “%(title)s”."),
        S.IN_PROGRESS: ("Work started", "%(who)s has started “%(title)s”."),
        S.PAYMENT_DUE: ("Job done – please pay", "%(who)s finished “%(title)s”. Pay the remaining %(balance)s "
                        "(cash or Chapa) to complete the booking."),
        S.COMPLETED: ("Job completed", "“%(title)s” is complete. Please rate your professional."),
        S.CANCELLED: ("Booking cancelled", "“%(title)s” was cancelled. The booking fee will be refunded."
                      if refunded else "“%(title)s” was cancelled."),
        S.DISPUTED: ("Problem reported",
                     "The professional reported a problem with “%(title)s”: %(reason)s. Degaf support will contact "
                     "you both." if role == "worker" else
                     "The customer reported a problem with “%(title)s”: %(reason)s. Degaf support will contact "
                     "you both."),
    }
    title, body = messages[to_status]
    if to_status == S.CANCELLED and from_status in (S.PENDING, S.AWAITING_PAYMENT):
        title = "Request cancelled"
        body = ("%(customer)s cancelled the request for “%(title)s”." if role == "customer"
                else "%(who)s can no longer take “%(title)s”.")
    params = {"who": who, "customer": booking.customer.full_name, "title": booking.title, "minutes": window,
              "fee": money(booking.commission_amount), "balance": money(booking.balance_due),
              "reason": word(Booking.DisputeReason(booking.dispute_reason).label if booking.dispute_reason else "")}
    recipients = [other] if other is not None else [booking.customer, booking.worker.user]
    for person in recipients:
        notify(person, title, body, kind="booking", data={"booking_id": booking.id, "status": to_status}, params=params)
    if to_status == S.AWAITING_PAYMENT:
        from apps.workers.services import touch_presence

        touch_presence(booking.worker, force=True)  # accepting means they are online now

    refresh_worker_stats(booking.worker)
    return booking


ONLINE_METHODS = {"chapa", "telebirr", "cbe_birr"}


@transaction.atomic
def mark_paid(booking, user, method, allow_online=False):
    """Record that the rest of the job price was paid to the professional (cash or bank transfer).

    Only the professional (or Degaf staff) confirms money they received; Chapa payments are confirmed by Chapa.
    """
    booking = Booking.objects.select_for_update().select_related("worker__user", "customer").get(pk=booking.pk)
    role = _role(booking, user)
    if role is None and booking.agency_id and booking.agency.owner_id == user.id:
        role = "worker"  # agency owner confirms for the team
    if role not in ("worker", "admin"):
        raise PermissionDenied(gettext("The professional confirms cash payments when they receive the money."))
    if booking.status not in (S.PAYMENT_DUE, S.COMPLETED):
        raise ValidationError(gettext("Payment is confirmed once the job is done."))
    if booking.payment_status == Booking.PaymentStatus.PAID:
        raise ValidationError(gettext("This booking is already paid."))
    if method in ONLINE_METHODS and not allow_online and not user.is_staff:
        raise ValidationError(gettext("Online payments are confirmed automatically by Chapa. "
                              "Use the 'Pay online' button instead."))
    booking.payment_method = method or booking.payment_method
    booking.payment_status = Booking.PaymentStatus.PAID
    booking.paid_at = timezone.now()
    booking.save(update_fields=["payment_method", "payment_status", "paid_at", "updated_at"])
    BookingEvent.objects.create(booking=booking, from_status=booking.status, to_status=booking.status,
                                actor=user, note=f"{booking.balance_due} ETB received "
                                f"({english(Booking.PaymentMethod(booking.payment_method).label) if booking.payment_method else 'Cash'})")
    completed = complete_if_paid(booking, user)
    notify(booking.customer, "Payment confirmed – booking completed" if completed else "Payment recorded",
           "%(pro)s confirmed your payment for %(ref)s. Thank you! Please rate your professional."
           if completed and not hasattr(booking, "review") else "%(pro)s confirmed your payment for %(ref)s. Thank you!",
           kind="booking", data={"booking_id": booking.id},
           params={"pro": booking.worker.user.full_name, "ref": booking.reference})
    return booking


def complete_if_paid(booking, actor=None):
    """A job that is done and now fully paid becomes completed (the caller holds the booking's row lock).

    Returns True when the booking was completed now.
    """
    if booking.status != S.PAYMENT_DUE or not booking.is_fully_paid:
        return False
    now = timezone.now()
    booking.status = S.COMPLETED
    booking.completed_at = now
    booking.save(update_fields=["status", "completed_at", "updated_at"])
    BookingEvent.objects.create(booking=booking, from_status=S.PAYMENT_DUE, to_status=S.COMPLETED, actor=actor,
                                note="Fully paid – booking completed")
    refresh_worker_stats(booking.worker)
    return True


def set_balance_method(booking, user, method):
    """The customer says how they'll pay the rest: cash to the professional, or Chapa in the app."""
    cfg = BookingSettings.load()
    if user != booking.customer:
        raise PermissionDenied(gettext("Only the customer chooses how to pay."))
    if method == "cash" and not cfg.allow_cash_balance:
        raise ValidationError(gettext("Cash payments are turned off. Please pay with Chapa."))
    if method == "chapa" and not cfg.allow_chapa_balance:
        raise ValidationError(gettext("Online payment of the rest is turned off. Please pay in cash."))
    if booking.payment_status == Booking.PaymentStatus.PAID:
        raise ValidationError(gettext("This booking is already paid."))
    booking.payment_method = method
    booking.save(update_fields=["payment_method", "updated_at"])
    if method == "cash" and booking.status in (S.PAYMENT_DUE, S.COMPLETED):
        notify(booking.worker.user, "Cash payment",
               "%(customer)s will pay %(amount)s in cash for %(ref)s. Confirm in the app when you receive it.",
               kind="booking", data={"booking_id": booking.id},
               params={"customer": booking.customer.full_name, "amount": money(booking.balance_due),
                       "ref": booking.reference})
    return booking


# ---------------------------------------------------------------------------
# Live tracking
# ---------------------------------------------------------------------------
# The professional's phone shares its position from the moment they accept until the work starts.
TRACK_STATUSES = (S.AWAITING_PAYMENT, S.ACCEPTED, S.ON_THE_WAY, S.ARRIVED, S.IN_PROGRESS)
ROUTE_STATUSES = (S.AWAITING_PAYMENT, S.ACCEPTED, S.ON_THE_WAY)
ROUTE_TTL = 90  # seconds a road route is reused while the professional stays on it
OFF_ROUTE_M = 120  # further than this from the route: ask for a new one


def record_location(booking, user, latitude, longitude, heading=None, speed=None, accuracy=None, mode=None):
    """The professional's phone sends its position (every few seconds while travelling).

    `mode` (car or foot, chosen on the directions screen) makes the customer's arrival time match how
    the professional actually travels.
    """
    from apps.workers.services import touch_presence

    if booking.worker.user_id != user.id:
        raise PermissionDenied(gettext("Only the professional on this job shares their location."))
    if booking.status not in TRACK_STATUSES:
        raise ValidationError(gettext("Live location is only shared for active jobs."))
    now = timezone.now()
    lat, lng = Decimal(str(round(float(latitude), 6))), Decimal(str(round(float(longitude), 6)))
    changes = {"worker_latitude": lat, "worker_longitude": lng, "worker_heading": heading, "worker_speed": speed,
               "worker_accuracy": accuracy, "worker_location_at": now}
    if mode in Booking.TripMode.values and mode != booking.trip_mode:
        changes["trip_mode"] = mode
        cache.delete(f"track-route:{booking.pk}")  # walking and driving take different roads
    Booking.objects.filter(pk=booking.pk).update(**changes)
    if booking.status in Booking.TRIP_STATUSES:
        last = booking.track_points.order_by("-recorded_at").values_list("recorded_at", flat=True).first()
        if last is None or (now - last).total_seconds() >= 4:
            TrackPoint.objects.create(booking=booking, latitude=lat, longitude=lng, heading=heading, speed=speed,
                                      accuracy=accuracy)
    touch_presence(booking.worker)
    booking.refresh_from_db()
    return booking


def _metres(a, b):
    """Fast distance in metres between [lng, lat] points (equirectangular, fine for a city)."""
    from math import cos, radians, sqrt

    x = radians(b[0] - a[0]) * cos(radians((a[1] + b[1]) / 2))
    y = radians(b[1] - a[1])
    return 6371000 * sqrt(x * x + y * y)


def _along(geometry, point):
    """Project `point` on the route: (metres off the route, metres left to the end)."""
    from math import cos, radians

    if len(geometry) < 2:
        return 0.0, _metres(point, geometry[-1]) if geometry else 0.0
    kx = cos(radians(point[1])) * 111320
    ky = 110540
    best = None
    for i in range(len(geometry) - 1):
        ax, ay = geometry[i]
        bx, by = geometry[i + 1]
        dx, dy = (bx - ax) * kx, (by - ay) * ky
        px, py = (point[0] - ax) * kx, (point[1] - ay) * ky
        seg = dx * dx + dy * dy
        t = 0.0 if seg == 0 else max(0.0, min(1.0, (px * dx + py * dy) / seg))
        off = ((px - t * dx) ** 2 + (py - t * dy) ** 2) ** 0.5
        if best is None or off < best[0]:
            best = (off, i, t)
    off, i, t = best
    seg_len = _metres(geometry[i], geometry[i + 1])
    left = seg_len * (1 - t) + sum(_metres(geometry[j], geometry[j + 1]) for j in range(i + 1, len(geometry) - 1))
    return off, left


def trip_mode(booking):
    """How the professional travels: what they chose on the directions screen, else driving."""
    return booking.trip_mode or Booking.TripMode.CAR


def _trip_route(booking, start, end):
    """Road route for the live map, reused for 90 s while the professional stays on it."""
    import time

    from apps.core.routing import get_route

    key = f"track-route:{booking.pk}"
    mode = trip_mode(booking)
    here = [start[1], start[0]]
    target = [round(end[1], 5), round(end[0], 5)]
    cached = cache.get(key)
    fresh = (cached and cached["target"] == target and cached.get("mode") == mode
             and time.time() - cached["at"] < ROUTE_TTL)
    if fresh and cached["source"] != "estimate":
        off, left = _along(cached["geometry"], here)
        if off <= OFF_ROUTE_M:
            return cached, left
    if fresh and cached["source"] == "estimate":  # server was down a moment ago: redraw, no network
        from apps.core.routing import _straight

        if cached["geometry"] and cached["geometry"][0] == here:
            return cached, cached["distance_m"]  # hasn't moved

        line = _straight(start, end, mode)
        entry = dict(cached, geometry=line["geometry"], distance_m=line["distance_m"],
                     duration_s=line["duration_s"], version=int(time.time() * 1000))
        cache.set(key, entry, ROUTE_TTL * 2)
        return entry, line["distance_m"]
    # Live tracking never waits for the routing server: an estimate now beats a road route in 8 seconds.
    moving = booking.worker_speed is not None and booking.worker_speed >= 2.5 and booking.worker_heading is not None
    route = get_route(start, end, mode, wait=False, timeout=4, alternatives=False,
                      heading=booking.worker_heading if moving and mode == "car" else None)
    entry = {"geometry": route["geometry"], "distance_m": route["distance_m"], "duration_s": route["duration_s"],
             "source": route.get("source", ""), "mode": mode, "steps": [],
             "target": target, "at": time.time(), "version": int(time.time() * 1000)}
    cache.set(key, entry, ROUTE_TTL * 2)
    return entry, route["distance_m"]


def tracking_payload(booking, include_route=True, viewer=None, have_version=None):
    """Live map data: where the professional is, the road to the job, km and minutes left.

    Fast enough to poll every few seconds: the road route is reused while the professional follows it,
    and its geometry is left out when the app already has that version (`have_version`).
    """
    from apps.core.geo import nearest_area
    from apps.core.routing import haversine_km

    has_pos = booking.worker_latitude is not None and booking.worker_longitude is not None
    has_dest = booking.latitude is not None and booking.longitude is not None
    worker = booking.worker
    # The professional sees the exact job place from the request on (not after a decline or cancellation).
    exact = viewer is None or viewer == booking.customer or getattr(viewer, "is_staff", False) \
        or booking.status in Booking.LOCATION_STATUSES
    data = {
        "booking": booking.id, "status": booking.status, "tracking": booking.is_tracking,
        "worker": {
            "name": worker.user.full_name, "avatar": worker.user.avatar.url if worker.user.avatar else None,
            "latitude": float(booking.worker_latitude) if has_pos else None,
            "longitude": float(booking.worker_longitude) if has_pos else None,
            "heading": booking.worker_heading, "speed": booking.worker_speed,
            "accuracy": booking.worker_accuracy, "updated_at": booking.worker_location_at,
        },
        "destination": {
            "latitude": float(booking.latitude) if has_dest and exact else None,
            "longitude": float(booking.longitude) if has_dest and exact else None,
            "address": booking.address if exact else nearest_area(booking.latitude, booking.longitude),
        },
        "distance_km": None, "duration_min": None, "route": None, "route_version": None, "trail": [],
        "accepted_at": booking.accepted_at, "on_the_way_at": booking.on_the_way_at, "arrived_at": booking.arrived_at,
        "trip_mode": trip_mode(booking),
    }
    if booking.is_tracking:
        points = list(booking.track_points.order_by("-recorded_at").values_list("longitude", "latitude")[:150])
        data["trail"] = [[float(x), float(y)] for x, y in reversed(points)]
    if has_pos and has_dest:
        start = (float(booking.worker_latitude), float(booking.worker_longitude))
        end = (float(booking.latitude), float(booking.longitude))
        data["distance_km"] = round(haversine_km(*start, *end), 2)
        if include_route and exact and booking.status in ROUTE_STATUSES:
            route, left = _trip_route(booking, start, end)
            total = route["distance_m"] or 1
            data["distance_km"] = round(left / 1000, 2)
            data["duration_min"] = max(1, round(route["duration_s"] * left / total / 60)) if left > 40 else 0
            data["route_version"] = route["version"]
            if str(have_version or "") != str(route["version"]):
                data["route"] = {k: route[k] for k in ("geometry", "distance_m", "duration_s", "source", "mode", "steps")}
    return data


@transaction.atomic
def resolve_dispute(booking, staff_user, outcome, note="", refund=False):
    """Degaf support closes a dispute: release payment to the worker or cancel (and refund)."""
    booking = Booking.objects.select_for_update().select_related("worker__user", "customer").get(pk=booking.pk)
    if booking.status != S.DISPUTED:
        raise ValidationError(gettext("Only disputed bookings can be resolved."))
    if not staff_user.is_staff:
        raise PermissionDenied(gettext("Only Degaf staff can resolve disputes."))
    from_status = booking.status
    now = timezone.now()
    if outcome == "complete":
        booking.work_done_at = booking.work_done_at or now
        if booking.final_price is None:
            booking.final_price = booking.quoted_price
        apply_commission(booking)
        if booking.is_fully_paid:
            booking.status = S.COMPLETED
            booking.completed_at = booking.completed_at or now
            summary = "%(ref)s: Dispute resolved in favour of the professional. The job is marked completed."
        else:  # still completed only once the customer pays the rest
            booking.status = S.PAYMENT_DUE
            summary = ("%(ref)s: Dispute resolved in favour of the professional. The job is done; the customer pays "
                       "the remaining %(balance)s to complete the booking.")
    elif outcome == "cancel":
        booking.status = S.CANCELLED
        booking.cancelled_at = now
        booking.cancelled_by = Booking.CancelledBy.ADMIN
        booking.cancellation_reason = note or "Cancelled after dispute review"
        if refund and booking.payment_status == Booking.PaymentStatus.PAID:
            booking.payment_status = Booking.PaymentStatus.REFUNDED
        summary = ("%(ref)s: Dispute resolved in favour of the customer. The booking is cancelled and the payment "
                   "refunded." if booking.payment_status == Booking.PaymentStatus.REFUNDED else
                   "%(ref)s: Dispute resolved in favour of the customer. The booking is cancelled.")
    else:
        raise ValidationError(gettext("Unknown outcome."))
    booking.save()
    params = {"ref": booking.reference, "balance": money(booking.balance_due)}
    BookingEvent.objects.create(booking=booking, from_status=from_status, to_status=booking.status,
                                actor=staff_user, note=(note or summary % {"ref": booking.reference,
                                                                            "balance": f"{booking.balance_due} ETB"})[:255])
    for person in (booking.customer, booking.worker.user):
        notify(person, "Dispute resolved", summary, kind="booking", data={"booking_id": booking.id}, params=params)
    refresh_worker_stats(booking.worker)
    return booking
