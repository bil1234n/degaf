"""Console search: forgiving, multi-word search used by every list page and the top search bar.

- Every word must match somewhere ("mahlet yoh" finds Mahlet Yohannes; "sara bole" finds Sara in Bole).
- Phone numbers match in any format: 0911 22 33 44, +251911223344, 251911223344 and 911223344 are the same.
- Case doesn't matter, and Amharic text works too.
"""
import re

from django.db.models import Q

MAX_QUERY = 100
MAX_WORDS = 6
PHONE_CHARS = re.compile(r"^[\d\s+\-().]+$")


def clean_query(raw):
    """The search text as typed, trimmed and limited so a pasted paragraph can't slow the console down."""
    return " ".join(str(raw or "").split())[:MAX_QUERY]


def phone_digits(text):
    """National part of an Ethiopian phone number typed in any format ('' if it isn't a number).

    0911223344 → 911223344, +251 911 223 344 → 911223344, 251911223344 → 911223344.
    """
    digits = re.sub(r"\D", "", text or "")
    if digits.startswith("251") and len(digits) > 3:
        digits = digits[3:]
    elif digits.startswith("0") and len(digits) > 1:
        digits = digits[1:]
    return digits


def _any(fields, value):
    condition = Q()
    for field in fields:
        condition |= Q(**{f"{field}__icontains": value})
    return condition


def search_q(query, fields, phone_fields=()):
    """A Q object for `query`, or None when there is nothing to search for.

    `fields` are text fields (name, reference, headline…); `phone_fields` hold phone numbers.
    """
    query = clean_query(query)
    if not query:
        return None
    words = query.split()[:MAX_WORDS]
    every_word = Q()
    for word in words:
        match = _any(fields, word)
        digits = phone_digits(word)
        if phone_fields and len(digits) >= 3:
            match |= _any(phone_fields, digits)
        every_word &= match
    # The whole query is a phone number typed with spaces or dashes ("0911 22 33 44").
    if phone_fields and len(words) > 1 and PHONE_CHARS.match(query):
        digits = phone_digits(query)
        if len(digits) >= 3:
            return every_word | _any(phone_fields, digits)
    return every_word


def apply(qs, query, fields, phone_fields=()):
    condition = search_q(query, fields, phone_fields)
    return qs.filter(condition) if condition is not None else qs


# Fields searched on each console list (and in the top search bar).
USER_FIELDS = ("first_name", "last_name", "email", "city", "sub_city")
USER_PHONES = ("phone",)

WORKER_FIELDS = ("user__first_name", "user__last_name", "user__email", "headline", "primary_category__name",
                 "primary_category__name_am", "primary_category__name_om", "primary_category__name_ar", "agency__name",
                 "city", "sub_city")
WORKER_PHONES = ("user__phone",)

AGENCY_FIELDS = ("name", "owner__first_name", "owner__last_name", "license_number", "tin_number", "email", "city",
                 "sub_city")
AGENCY_PHONES = ("owner__phone", "phone")

BOOKING_FIELDS = ("reference", "title", "address", "customer__first_name", "customer__last_name",
                  "worker__user__first_name", "worker__user__last_name", "category__name", "category__name_am",
                  "category__name_om", "category__name_ar", "agency__name")
BOOKING_PHONES = ("customer__phone", "worker__user__phone")

PAYMENT_FIELDS = ("tx_ref", "provider_reference", "method", "user__first_name", "user__last_name",
                  "booking__reference")
PAYMENT_PHONES = ("user__phone",)
