"""Booking texts the server saves (timeline notes, cancel reasons) are kept in English, so they read the same for
everybody, and shown in the reader's language: a note is matched against the English templates below and translated
when the app asks in Amharic, Afaan Oromo or Arabic. Text a person typed stays as they wrote it.
"""
import re

from django.utils import translation
from django.utils.translation import gettext, gettext_noop

from apps.notifications.services import money

# Whole notes saved as written here.
FIXED = (
    gettext_noop("Request sent"),
    gettext_noop("Booking fee paid after cancellation – refund due"),
    gettext_noop("Fully paid – booking completed"),
    gettext_noop("Waiting for the rest of the payment before the booking is completed"),
    gettext_noop("The booking fee was not paid in time."),
    gettext_noop("Booking fee not paid in time"),
    gettext_noop("The professional didn't answer in time."),
    gettext_noop("No answer from the professional"),
    gettext_noop("Cancelled after dispute review"),
    gettext_noop("Cancelled by the professional"),
    gettext_noop("Cancelled by the customer"),
    gettext_noop("Cancelled by Degaf"),
    gettext_noop("Paid after the booking was cancelled"),
)

# Notes with values in them: (English template, the names that hold an amount in birr).
TEMPLATES = (
    gettext_noop("Paid online via Chapa (%(ref)s)"),
    gettext_noop("Booking fee paid (%(amount)s) – booked"),
    gettext_noop("Booking fee refunded (%(amount)s)"),
    gettext_noop("%(amount)s received (%(method)s)"),
    gettext_noop("%(ref)s: Dispute resolved in favour of the professional. The job is marked completed."),
    gettext_noop("%(ref)s: Dispute resolved in favour of the professional. The job is done; the customer pays the "
                 "remaining %(balance)s to complete the booking."),
    gettext_noop("%(ref)s: Dispute resolved in favour of the customer. The booking is cancelled and the payment "
                 "refunded."),
    gettext_noop("%(ref)s: Dispute resolved in favour of the customer. The booking is cancelled."),
)
AMOUNTS = {"amount", "balance"}


def _pattern(template):
    parts = re.split(r"%\((\w+)\)s", template)
    regex = "".join(re.escape(p) if i % 2 == 0 else f"(?P<{p}>.+?)" for i, p in enumerate(parts))
    return re.compile(f"^{regex}$", re.S)


PATTERNS = [(t, _pattern(t)) for t in TEMPLATES]


def english(label):
    """A choice label (lazy) in English, for saving."""
    with translation.override("en"):
        return str(label)


def _reason_labels():
    from .models import Booking

    with translation.override("en"):
        return {str(label) for _, label in Booking.CancelReason.choices + Booking.DisputeReason.choices}


def _lang():
    return (translation.get_language() or "en")[:2]


def _value(name, value):
    if name in AMOUNTS:
        number = value.removesuffix(" ETB").replace(",", "")
        return money(number)(_lang())
    if name == "method":
        return gettext(value)
    return value


def shown(text):
    """A saved English note or reason in the language of this request (anything else unchanged)."""
    if not text or _lang() == "en":
        return text
    translated = gettext(text)
    if translated != text:
        return translated
    for template, pattern in PATTERNS:
        match = pattern.match(text)
        if match:
            values = {k: _value(k, v) for k, v in match.groupdict().items()}
            try:
                return gettext(template) % values
            except (KeyError, ValueError, TypeError):
                return text
    reason, sep, details = text.partition(": ")
    if reason in _reason_labels():
        return gettext(reason) + (sep + details if sep else "")
    return text
