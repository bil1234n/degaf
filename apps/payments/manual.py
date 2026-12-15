"""Manual payments: pay outside the app, send the proof, get it checked twice.

Who receives what:
- booking fee and membership → Degaf's accounts (set in the console). Degaf staff confirm the money arrived.
- the rest of the job price → the professional's accounts (or the agency owner's for team jobs), set in the
  app. The professional confirms the money arrived.

A payment is applied (booked / paid / membership active) only after the receiver confirms it. The automatic
check with the bank (receipts.py) tells the receiver whether the proof is real before they confirm.
"""
import hashlib
import ipaddress
import logging
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.bookings.models import Booking, BookingSettings
from apps.memberships.models import Subscription
from apps.notifications.services import money, notify, word

from . import receipts
from .models import ManualPayment, Payment, PaymentAccount

logger = logging.getLogger(__name__)
P = Payment.Purpose
MS = ManualPayment.Status
# Vercel refuses request bodies over 4.5 MB, so files stay under 4 MB (the app shrinks screenshots well below).
MAX_FILE_BYTES = 4 * 1024 * 1024
POLL_EVERY = timedelta(seconds=3)
REPLAY_EVERY = timedelta(seconds=30)  # ask links.et again for the answer of a call that got no answer in time
PENDING_LIMIT = timedelta(minutes=10)  # after that a person checks it (a late answer is still applied)


def enabled():
    return BookingSettings.load().allow_manual_payments


def payee_for(purpose, booking=None):
    """None = Degaf; otherwise the user whose accounts receive the money."""
    if purpose == P.BOOKING and booking is not None:
        return booking.agency.owner if booking.agency_id and booking.agency.owner_id else booking.worker.user
    return None


def accounts_for(payee):
    qs = PaymentAccount.objects.filter(is_active=True)
    return qs.filter(owner__isnull=True) if payee is None else qs.filter(owner=payee)


def target(user, purpose, booking=None, subscription=None):
    """Check the customer may pay this now; returns (amount, not_before) or raises ValidationError."""
    if purpose == P.BOOKING_FEE:
        if booking is None or user != booking.customer:
            raise PermissionDenied(gettext("Only the customer can pay the booking fee."))
        if booking.status != Booking.Status.AWAITING_PAYMENT or booking.fee_status != Booking.FeeStatus.UNPAID:
            raise ValidationError(gettext("This booking doesn't need a booking fee payment."))
        if booking.commission_amount <= 0:
            raise ValidationError(gettext("This booking has no booking fee."))
        return booking.commission_amount, booking.accepted_at or booking.created_at
    if purpose == P.BOOKING:
        if booking is None or user != booking.customer:
            raise PermissionDenied(gettext("Only the customer can pay for this booking."))
        if booking.status not in (Booking.Status.PAYMENT_DUE, Booking.Status.COMPLETED):
            raise ValidationError(gettext("You can pay once the professional marks the job as done."))
        if booking.payment_status == Booking.PaymentStatus.PAID or booking.balance_due <= 0:
            raise ValidationError(gettext("This booking is already paid."))
        return booking.balance_due, booking.created_at
    if purpose == P.SUBSCRIPTION:
        if subscription is None or subscription.user_id != user.id:
            raise PermissionDenied(gettext("This membership belongs to another account."))
        if subscription.status != Subscription.Status.PENDING_PAYMENT or subscription.amount <= 0:
            raise ValidationError(gettext("This membership is not waiting for payment."))
        return subscription.amount, subscription.created_at
    raise ValidationError(gettext("Unknown payment."))


def max_tries():
    """Receipts a customer may send for one payment; every one costs a bank check. Then only Chapa is left."""
    return max(1, int(getattr(settings, "MANUAL_PAYMENT_MAX_TRIES", 2)))


def sent_for(purpose, booking=None, subscription=None):
    """Every transfer sent for this payment, newest first."""
    return ManualPayment.objects.filter(purpose=purpose, booking=booking, subscription=subscription) \
        .order_by("-created_at", "-id")


def tries_left(purpose, booking=None, subscription=None):
    return max(0, max_tries() - sent_for(purpose, booking, subscription).count())


def options(user, purpose, booking=None, subscription=None):
    """What the pay-by-transfer screen shows: amount, who receives it, the accounts, an open payment, tries."""
    amount, _ = target(user, purpose, booking, subscription)
    payee = payee_for(purpose, booking)
    sent = sent_for(purpose, booking, subscription)
    used = sent.count()
    return {
        "enabled": enabled(),
        "amount": amount,
        "payee": "degaf" if payee is None else "professional",
        "payee_name": "Degaf" if payee is None else payee.full_name,
        "accounts": list(accounts_for(payee)),
        "verification": receipts.configured(),
        "open_payment": sent.filter(status__in=ManualPayment.OPEN_STATUSES).first(),
        "last_payment": sent.first(),
        "tries_max": max_tries(),
        "tries_used": used,
        "tries_left": max(0, max_tries() - used),
    }


def _sha256(file_obj):
    digest = hashlib.sha256()
    file_obj.seek(0)
    for chunk in iter(lambda: file_obj.read(65536), b""):
        digest.update(chunk)
    file_obj.seek(0)
    return digest.hexdigest()


def _file_kind(file_obj):
    """(kind, extension) from the file's first bytes – never from its name or the phone's content type, so
    nothing but a real JPG / PNG / WebP / PDF is stored (an SVG or HTML "screenshot" could run scripts)."""
    head = file_obj.read(1024)
    file_obj.seek(0)
    if head[:3] == b"\xff\xd8\xff":
        return "image", "jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image", "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image", "webp"
    if b"%PDF-" in head:
        return "pdf", "pdf"
    return "", ""


def _duplicate(reference="", url="", file_hash="", exclude=None):
    """An earlier payment (not failed / rejected) that used the same receipt."""
    q = Q()
    if reference:
        q |= Q(reference__iexact=reference) | Q(verified_reference__iexact=reference)
    if url:
        q |= Q(receipt_url=url)
    if file_hash:
        q |= Q(file_hash=file_hash)
    if not q:
        return None
    qs = ManualPayment.objects.filter(q).exclude(status__in=(MS.FAILED, MS.REJECTED))
    if exclude:
        qs = qs.exclude(pk=exclude)
    return qs.values_list("id", flat=True).first()


def _no_tries_left():
    return ValidationError(gettext("You've used all %(max)s tries to send a receipt for this payment. "
                                   "Please pay with Chapa.") % {"max": max_tries()})


def _lock(booking=None, subscription=None):
    """One transfer at a time per payment: two requests at once can't both use the last try."""
    if booking is not None:
        Booking.objects.select_for_update().filter(pk=booking.pk).first()
    if subscription is not None:
        Subscription.objects.select_for_update().filter(pk=subscription.pk).first()


def _sent_before(sent, reference="", url="", file_hash=""):
    """This same proof was already sent for this payment and didn't pass: sending it again can't change that."""
    q = Q()
    if file_hash:
        q |= Q(file_hash=file_hash)
    if url:
        q |= Q(receipt_url=url)
    if reference:
        q |= Q(reference__iexact=reference) | Q(verified_reference__iexact=reference)
    return bool(q) and sent.filter(q, status__in=(MS.FAILED, MS.REJECTED)).exists()


def submit(user, purpose, account_id, proof_text="", receipt_url="", file=None, note="", booking=None,
           subscription=None, site=""):
    """The customer sends the proof of a transfer. Checked right away; the receiver is asked to confirm.

    `site` is this server's public address: links.et sends a slow answer to our webhook there."""
    if not enabled():
        raise ValidationError(gettext("Paying by transfer is turned off. Please use Chapa."))
    amount, not_before = target(user, purpose, booking, subscription)
    payee = payee_for(purpose, booking)
    account = accounts_for(payee).filter(pk=account_id).first()
    if account is None:
        raise ValidationError({"account": gettext("Choose the account you paid to.")})
    sent = sent_for(purpose, booking, subscription)
    if sent.filter(status__in=ManualPayment.OPEN_STATUSES).exists():
        raise ValidationError(gettext("You already sent a payment for this. Please wait until it is checked."))
    if sent.count() >= max_tries():
        raise _no_tries_left()

    url, reference = receipts.extract(f"{receipt_url} {proof_text}".strip(), account.provider)
    file_kind, file_hash, pdf_text = "", "", ""
    if file is not None:
        if file.size > MAX_FILE_BYTES:
            raise ValidationError({"file": gettext("The file is too big (4 MB at most). Send a screenshot instead.")})
        file_kind, ext = _file_kind(file)
        if not file_kind:
            raise ValidationError({"file": gettext("Send a screenshot (JPG or PNG) or a PDF receipt.")})
        file.name = f"receipt.{ext}"  # stored under a random name with the real type's extension
        file_hash = _sha256(file)
        if file_kind == "pdf" and not (url or reference):
            pdf_text = receipts.pdf_text(file)
            url, reference = receipts.extract(pdf_text, account.provider)
    image_b64 = receipts.image_base64(file) if file_kind == "image" else ""
    if not (url or reference or file is not None):
        raise ValidationError({"proof": gettext("Add the reference number, the receipt link or a screenshot of the receipt.")})
    if url and receipts.provider_for_url(url) and receipts.provider_for_url(url) != account.provider \
            and account.provider != "other":
        raise ValidationError({"proof": gettext("This receipt link is from another bank than %(bank)s. "
                                                "Choose the account you really paid to.") % {"bank": account.label}})

    if _sent_before(sent, reference, url[:500], file_hash):
        raise ValidationError({"proof": gettext("You already sent this receipt and it didn't pass the check. "
                                                "Send the receipt of your payment to the account shown.")})

    with transaction.atomic():
        _lock(booking, subscription)
        if sent.filter(status__in=ManualPayment.OPEN_STATUSES).exists():
            raise ValidationError(gettext("You already sent a payment for this. Please wait until it is checked."))
        if sent.count() >= max_tries():
            raise _no_tries_left()
        mp = ManualPayment.objects.create(
            purpose=purpose, booking=booking, subscription=subscription, payer=user, payee=payee, account=account,
            provider=account.provider, account_label=account.label, account_name=account.account_name,
            account_number=account.account_number, amount=amount, reference=reference, receipt_url=url[:500],
            file_kind=file_kind, file_hash=file_hash, note=(note or "")[:255],
            verification={"pdf_text": pdf_text[:2000]} if pdf_text else {},
        )
    if file is not None:
        try:  # stored after the try is counted, outside the lock (the upload takes a moment)
            mp.receipt_file = file
            mp.save(update_fields=["receipt_file", "updated_at"])
        except Exception:
            mp.delete()  # nothing was checked: this doesn't use a try
            raise
    run_checks(mp, not_before=not_before, image_b64=image_b64, site=site)
    mp.refresh_from_db()
    _announce(mp, payer=False)  # the customer sees the result on screen
    return mp


def _expect(mp):
    expect = {"amount": float(mp.amount)}
    if mp.account_number and "*" not in mp.account_number:
        expect["receiverAccount"] = mp.account_number
    if mp.account_name:
        expect["receiverName"] = mp.account_name
    return expect


def _not_before(mp):
    if mp.purpose == P.BOOKING_FEE and mp.booking_id:
        return mp.booking.accepted_at or mp.booking.created_at
    if mp.booking_id:
        return mp.booking.created_at
    if mp.subscription_id:
        return mp.subscription.created_at
    return None


def _stored_image_b64(mp):
    try:
        with mp.receipt_file.open("rb") as fh:
            return receipts.image_base64(fh)
    except Exception:  # noqa: BLE001 - storage unreachable: a person checks the screenshot
        logger.info("Could not read the stored receipt of manual payment %s", mp.pk, exc_info=True)
        return ""


def webhook_token(mp_id):
    return salted_hmac("degaf.links-et.webhook", str(mp_id)).hexdigest()[:32]


def webhook_url(mp, site):
    """Where links.et sends the result: only a public https address (links.et refuses anything else)."""
    site = (site or "").strip().rstrip("/")
    parts = urlparse(site)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or host == "localhost" or host.endswith((".local", ".internal", ".lan")):
        return ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved):
        return ""
    return f"{site}/api/v1/payments/links-et/webhook/?mp={mp.pk}&token={webhook_token(mp.pk)}"


def _request_for(mp, kind, image_b64=""):
    """What links.et is asked to check, rebuilt from the payment (the same body for a repeat)."""
    if kind == "url":
        url = mp.receipt_url or receipts.receipt_url_for(mp.provider, mp.reference, mp.account_number)
        return {"url": url} if url else None
    if kind == "reference":
        return {"reference": mp.reference} if mp.reference else None
    if kind == "image":
        b64 = image_b64 or (_stored_image_b64(mp) if mp.receipt_file else "")
        return {"image_b64": b64} if b64 else None
    return None


def _waiting(mp, key, kind, hook):
    """Remember the call in flight: if no answer comes in time, the same key collects it later."""
    now = timezone.now().isoformat()
    info = dict(mp.verification or {})
    info["pending"] = {"key": key, "kind": kind, "hook": hook, "since": now, "asked": now}
    mp.verification = info
    mp.save(update_fields=["verification", "updated_at"])


def run_checks(mp, not_before=None, image_b64="", site=""):
    """Check the proof with the bank (links.et) and record the result."""
    not_before = not_before or _not_before(mp)
    dup = _duplicate(mp.reference, mp.receipt_url, mp.file_hash, exclude=mp.pk)
    if dup:
        _set(mp, MS.FAILED, [receipts.check("unique", False, f"This receipt was already used for payment #{dup}")],
             reason="This receipt was already used for another payment.")
        return mp
    if not receipts.configured():
        _set(mp, MS.REVIEW, [receipts.check("genuine", None, "Automatic bank check is off – a person checks it"),
                             receipts.check("unique", True, "Not used for any other Degaf payment")], source="manual")
        return mp

    client = receipts.LinksEt()
    url = mp.receipt_url or receipts.receipt_url_for(mp.provider, mp.reference, mp.account_number)
    if url and not receipts.provider_for_url(url):
        _set(mp, MS.REVIEW, [receipts.check("genuine", None, "Link from an unknown site – a person checks it")],
             source="manual")
        return mp
    if url:
        kind = "url"
    elif mp.reference and mp.provider == "telebirr":
        kind = "reference"
    elif mp.file_kind == "image" and (image_b64 or mp.receipt_file):
        kind = "image"
    else:
        hint = ("For this bank, add the receipt link or a screenshot – the reference alone can't be checked."
                if mp.reference else "Nothing the bank can check was sent.")
        _set(mp, MS.REVIEW, [receipts.check("genuine", None, hint)], source="manual")
        return mp
    request = _request_for(mp, kind, image_b64)
    if request is None:
        _apply_result(mp, {"state": "error", "error": "Unreadable image"}, not_before)
        return mp
    hook, key = webhook_url(mp, site), receipts.new_key()
    _waiting(mp, key, kind, hook)
    res = client.verify(**request, expect=_expect(mp), webhook_url=hook, idempotency_key=key)
    if res["state"] == "error" and hook and res.get("code") == "invalid_request":
        # links.et refused something in the call – maybe our webhook address: ask once more without it.
        key = receipts.new_key()
        _waiting(mp, key, kind, "")
        res = client.verify(**request, expect=_expect(mp), idempotency_key=key)
    _apply_result(mp, res, not_before)
    return mp


def _apply_result(mp, res, not_before=None):
    mp.verify_source = "links.et"
    mp.verify_polled_at = timezone.now()
    if res["state"] == "queued" or (res["state"] == "error" and res.get("network")):
        # Still running at links.et (or no answer in time): "Pending". The answer comes by webhook or poll.
        mp.status = MS.CHECKING
        if res.get("request_id"):
            mp.verify_request_id = res["request_id"][:64]
        mp.save(update_fields=["status", "verify_source", "verify_request_id", "verify_polled_at", "updated_at"])
        return
    info = dict(mp.verification or {})
    info.pop("pending", None)  # answered
    mp.verification = info
    if res["state"] == "error":
        if res.get("code") == "detection_failed":
            # links.et's reader found no payment receipt in the picture.
            _set(mp, MS.FAILED, [receipts.check("readable", False, "No payment receipt could be read in this picture")],
                 reason="We couldn't read a payment receipt in this picture.", source="links.et")
            return
        # Quota, rate limit, outage, bad key… don't blame the customer: a person checks it.
        _set(mp, MS.REVIEW, [receipts.check("genuine", None, f"Bank check unavailable ({res.get('error', '')[:80]})")],
             source="links.et")
        return
    data = res.get("data") or {}
    fields_ref = receipts.receipt_fields((data.get("upstream", {}).get("result") or data).get("receipt") or {})
    dup = _duplicate(receipts.normalize_reference(fields_ref.get("reference")), exclude=mp.pk) \
        if fields_ref.get("reference") else None
    status, checks, fields = receipts.evaluate(data, mp.amount, not_before or _not_before(mp), duplicate_of=dup)
    mp.verified_amount = fields.get("amount")
    mp.verified_sender = fields.get("sender", "")[:120]
    mp.verified_receiver = fields.get("receiver", "")[:120]
    mp.verified_receiver_account = fields.get("account", "")[:60]
    mp.verified_reference = receipts.normalize_reference(fields.get("reference", ""))[:80]
    mp.verified_paid_at = fields.get("date", "")[:40]
    if not mp.reference and mp.verified_reference:
        mp.reference = mp.verified_reference
    keep = {k: data.get(k) for k in ("ok", "providerKey", "fetchedAt", "cached", "history", "receiverCheck",
                                     "amountCheck", "error") if k in data}  # never store resolvedUrl (a credential)
    keep["receipt"] = (data.get("upstream", {}).get("result") or data).get("receipt")
    mp.verification = {**(mp.verification or {}), "links_et": keep}
    failed = [c for c in checks if c["ok"] is False]
    _set(mp, status, checks, reason=failed[0]["detail"] if failed else "", source="links.et")


def _set(mp, status, checks, reason="", source=None):
    mp.status = status
    mp.checks = checks
    mp.failure_reason = reason[:255]
    if source:
        mp.verify_source = source
    mp.save()


def _when(value):
    return parse_datetime(value) if isinstance(value, str) else None


def refresh(mp, slow=True):
    """While the bank's answer is pending, ask links.et for it (at most every few seconds).

    - links.et gave a requestId: ask for that request's result (free).
    - our call got no answer in time: repeat it with the same Idempotency-Key – links.et answers with the first
      call's result without checking (or charging) again. Only when `slow` (it may take a few seconds).
    - nothing after 10 minutes: a person checks it; a late answer (webhook) is still applied.
    """
    if mp.status != MS.CHECKING:
        return mp
    now = timezone.now()
    if mp.verify_polled_at and now - mp.verify_polled_at < POLL_EVERY:
        return mp
    # Claim this poll: of two requests at the same moment only one asks links.et.
    if not ManualPayment.objects.filter(pk=mp.pk, status=MS.CHECKING, verify_polled_at=mp.verify_polled_at) \
            .update(verify_polled_at=now):
        mp.refresh_from_db()
        return mp
    mp.verify_polled_at = now
    pending = (mp.verification or {}).get("pending") or {}
    if receipts.configured():
        res = None
        if mp.verify_request_id:
            res = receipts.LinksEt().poll(mp.verify_request_id)
        elif slow and pending.get("key") and now - (_when(pending.get("asked")) or mp.created_at) >= REPLAY_EVERY:
            res = _repeat(mp, pending)
        if res and (res["state"] in ("done", "queued") or res.get("code") == "detection_failed"):
            _apply_result(mp, res)  # an error here (busy, rate limit…) just means: ask again later
    mp.refresh_from_db()
    started = _when(pending.get("since")) or mp.created_at
    if mp.status == MS.CHECKING and now - started > PENDING_LIMIT:
        _set(mp, MS.REVIEW, [receipts.check("genuine", None, "The bank took too long – a person checks it")])
    if mp.status != MS.CHECKING:
        _announce(mp)
    return mp


def _repeat(mp, pending):
    """The same call again (same Idempotency-Key, same body): links.et replays the first call's answer."""
    info = dict(mp.verification or {})
    info["pending"] = {**pending, "asked": timezone.now().isoformat()}
    mp.verification = info
    mp.save(update_fields=["verification", "updated_at"])
    request = _request_for(mp, pending.get("kind"))
    if request is None:
        return None
    return receipts.LinksEt().verify(**request, expect=_expect(mp), webhook_url=pending.get("hook", ""),
                                     idempotency_key=pending["key"], timeout=12)


def apply_webhook(mp_id, event):
    """links.et sent a check's result to our webhook (signature already verified). True when it was applied."""
    event_id = str(event.get("id") or "")[:80]
    kind = str(event.get("type") or "")
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    with transaction.atomic():
        mp = ManualPayment.objects.select_for_update().filter(pk=mp_id).first()
        if mp is None:
            return False
        info = dict(mp.verification or {})
        seen = list(info.get("events") or [])
        if event_id and event_id in seen:
            return False  # delivered twice
        if event_id:
            info["events"] = (seen + [event_id])[-10:]
        mp.verification = info
        mp.save(update_fields=["verification", "updated_at"])
        # Waiting for the bank: "Pending", or handed to a person because the answer took too long.
        if not (mp.status == MS.CHECKING or (mp.status == MS.REVIEW and info.get("pending"))):
            return False
        failed_read = kind.startswith("image") and kind.endswith(".failed")
        _apply_result(mp, receipts.interpret(502 if failed_read else 200, data))
    mp.refresh_from_db()
    _announce(mp)
    return True


def _announce(mp, payer=True):
    """Tell the receiver (and the customer, when the answer came after they sent it) – once per outcome."""
    if mp.status == MS.CHECKING:
        return
    with transaction.atomic():
        row = ManualPayment.objects.select_for_update().filter(pk=mp.pk).first()
        if row is None or row.status != mp.status:
            return
        info = dict(row.verification or {})
        if info.get("announced") == row.status:
            return
        info["announced"] = row.status
        ManualPayment.objects.filter(pk=row.pk).update(verification=info)
    mp.verification = info
    _tell_receiver(mp)
    if payer:
        _tell_payer(mp)


def _tell_payer(mp):
    """The bank's answer came after the customer's "Pending" screen: tell them how it went."""
    name = "Degaf" if mp.payee_id is None else mp.payee.full_name
    if mp.status == MS.VERIFIED:
        title, body = "Receipt verified", "The bank confirmed your transfer of %(amount)s. %(name)s will confirm it soon."
    elif mp.status == MS.REVIEW:
        title, body = ("Receipt waiting for a check",
                       "We couldn't check your transfer of %(amount)s automatically. %(name)s will check the account "
                       "and confirm.")
    elif mp.status == MS.FAILED:
        left = tries_left(mp.purpose, mp.booking, mp.subscription)
        title = "Receipt not accepted"
        body = ("Your receipt for %(amount)s didn't pass the bank check. Send the right receipt (tries left: %(left)s)."
                if left else "Your receipt for %(amount)s didn't pass the bank check. Please pay with Chapa.")
    else:
        return
    notify(mp.payer, title, body, params={"amount": money(mp.amount), "name": name,
                                          "left": tries_left(mp.purpose, mp.booking, mp.subscription)},
           kind="booking" if mp.booking_id else "membership",
           data={"booking_id": mp.booking_id, "manual_payment_id": mp.id} if mp.booking_id
           else {"subscription_id": mp.subscription_id, "manual_payment_id": mp.id})


def recheck(mp, user, site=""):
    """Ask the bank again. Customers only collect a pending answer (each new check costs); staff can re-run it."""
    if not (user.is_staff or user == mp.payer):
        raise PermissionDenied(gettext("You can't re-check this payment."))
    if mp.status in (MS.CONFIRMED, MS.REJECTED):
        raise ValidationError(gettext("This payment is already settled."))
    if mp.status == MS.CHECKING and (mp.verify_request_id or (mp.verification or {}).get("pending")):
        return refresh(mp)  # the bank is still on it: just ask for the answer
    if mp.status == MS.VERIFIED and not user.is_staff:
        return mp  # already confirmed by the bank – nothing more to check
    if not user.is_staff:
        raise ValidationError(gettext("Only Degaf staff can check this payment with the bank again."))
    if mp.status == MS.FAILED and ManualPayment.objects.filter(
            purpose=mp.purpose, booking_id=mp.booking_id, subscription_id=mp.subscription_id,
            status__in=ManualPayment.OPEN_STATUSES).exclude(pk=mp.pk).exists():
        raise ValidationError(gettext("You already sent newer proof for this payment."))
    mp.status = MS.CHECKING
    mp.verify_request_id = ""
    info = dict(mp.verification or {})
    info.pop("pending", None)
    mp.verification = info
    mp.save(update_fields=["status", "verify_request_id", "verification", "updated_at"])
    run_checks(mp, site=site)
    mp.refresh_from_db()
    _announce(mp, payer=False)  # it passes now: the receiver has something to confirm
    return mp


def already_paid(mp):
    """What this transfer pays for was settled another way meanwhile (Chapa, cash or another transfer)."""
    if mp.booking_id and mp.purpose in (P.BOOKING_FEE, P.BOOKING):
        booking = Booking.objects.select_for_update().get(pk=mp.booking_id)
        if mp.purpose == P.BOOKING_FEE:
            return booking.fee_status != Booking.FeeStatus.UNPAID
        return booking.payment_status == Booking.PaymentStatus.PAID
    if mp.subscription_id:
        return Subscription.objects.filter(pk=mp.subscription_id, status=Subscription.Status.ACTIVE).exists()
    return False


def can_confirm(mp, user):
    """Degaf staff confirm money paid to Degaf; the professional / agency owner confirms money paid to them."""
    if user.is_staff:
        return True
    return mp.payee_id is not None and mp.payee_id == user.id


def _tell_receiver(mp):
    if mp.status not in (MS.VERIFIED, MS.REVIEW) or mp.payee_id is None:
        return  # Degaf's own payments wait in the console queue
    body = ("%(payer)s says they sent %(amount)s to your %(account)s (%(last4)s) for %(ref)s. The bank confirmed the receipt."
            if mp.status == MS.VERIFIED else
            "%(payer)s says they sent %(amount)s to your %(account)s (%(last4)s) for %(ref)s. Please check your account.")
    notify(mp.payee, "Did you receive this payment?", body,
           kind="booking", data={"booking_id": mp.booking_id, "manual_payment_id": mp.id},
           params={"payer": mp.payer.full_name, "amount": money(mp.amount), "account": mp.account_label,
                   "last4": mp.account_number[-4:], "ref": mp.booking.reference if mp.booking_id else word("a payment")})


@transaction.atomic
def confirm(mp, user):
    """The receiver says the money arrived: apply the payment."""
    mp = ManualPayment.objects.select_for_update().get(pk=mp.pk)
    if not can_confirm(mp, user):
        raise PermissionDenied(gettext("Only the person who received the money can confirm it."))
    if mp.status == MS.CONFIRMED:
        return mp
    if mp.status == MS.REJECTED:
        raise ValidationError(gettext("This payment was rejected."))
    if mp.status == MS.CHECKING and not user.is_staff:
        raise ValidationError(gettext("The bank check is still running. Try again in a moment."))
    if already_paid(mp):
        raise ValidationError(gettext("This is already paid another way (Chapa, cash or another transfer). If this money "
                              "also arrived, send it back to the customer and mark this transfer as not received."))
    now = timezone.now()
    mp.status = MS.CONFIRMED
    mp.receiver_confirmed_by = user
    mp.receiver_confirmed_at = now
    if mp.purpose == P.BOOKING:
        from apps.bookings.services import mark_paid

        method = {"telebirr": Booking.PaymentMethod.TELEBIRR, "cbebirr": Booking.PaymentMethod.CBE_BIRR}.get(
            mp.provider, Booking.PaymentMethod.BANK_TRANSFER)
        mp.save()
        mark_paid(mp.booking, user, method, allow_online=True)
        return mp
    payment = Payment.objects.create(
        user=mp.payer, purpose=mp.purpose, booking=mp.booking, subscription=mp.subscription, amount=mp.amount,
        status=Payment.Status.SUCCESS, provider="manual", method=mp.provider,
        provider_reference=(mp.verified_reference or mp.reference)[:80], paid_at=now, verified_at=now,
        raw_response={"manual_payment": mp.id, "checks": mp.checks},
    )
    mp.payment = payment
    mp.save()
    from .services import _apply_success

    _apply_success(payment)
    return mp


@transaction.atomic
def reject(mp, user, reason):
    mp = ManualPayment.objects.select_for_update().get(pk=mp.pk)
    if not can_confirm(mp, user):
        raise PermissionDenied(gettext("Only the person who should have received the money can reject it."))
    if mp.status in (MS.CONFIRMED, MS.REJECTED):
        raise ValidationError(gettext("This payment is already settled."))
    reason = " ".join((reason or "").split())[:255]
    if len(reason) < 3:
        raise ValidationError({"reason": gettext("Tell the customer what is wrong.")})
    mp.status = MS.REJECTED
    mp.rejection_reason = reason
    mp.receiver_confirmed_by = user
    mp.receiver_confirmed_at = timezone.now()
    mp.save()
    who = "Degaf" if mp.payee_id is None else mp.payee.full_name
    notify(mp.payer, "Payment not confirmed",
           "%(who)s couldn't confirm your %(amount)s payment: %(reason)s. You can send the proof again."
           if tries_left(mp.purpose, mp.booking, mp.subscription) else
           "%(who)s couldn't confirm your %(amount)s payment: %(reason)s. Please pay with Chapa.",
           params={"who": who, "amount": money(mp.amount), "reason": reason},
           kind="booking" if mp.booking_id else "membership",
           data={"booking_id": mp.booking_id} if mp.booking_id else {"subscription_id": mp.subscription_id})
    return mp


def open_fee_booking_ids(grace_minutes=30):
    """Bookings whose fee payment is being checked (or was just refused) – they must not expire meanwhile."""
    since = timezone.now() - timedelta(minutes=grace_minutes)
    return ManualPayment.objects.filter(purpose=P.BOOKING_FEE).filter(
        Q(status__in=ManualPayment.OPEN_STATUSES) | Q(updated_at__gte=since)).values("booking_id")
