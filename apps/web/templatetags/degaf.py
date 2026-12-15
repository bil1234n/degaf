from decimal import Decimal

from django import template
from django.utils.html import format_html
from django.utils.translation import gettext

register = template.Library()

STATUS_TONES = {
    "success": "success", "failed": "danger",
    # bookings
    "pending": "warning", "accepted": "info", "in_progress": "violet", "completed": "success",
    "declined": "danger", "cancelled": "muted", "disputed": "danger",
    "awaiting_payment": "warning", "on_the_way": "info", "arrived": "violet", "payment_due": "warning",
    # booking fee / payouts
    "refund_due": "danger", "due": "warning", "split": "success", "none": "muted",
    # payments
    "paid": "success", "unpaid": "warning", "refunded": "muted",
    # verification
    "verified": "success", "unverified": "muted", "rejected": "danger",
    # manual payments
    "checking": "info", "review": "warning", "confirmed": "success",
    # subscriptions / invitations
    "active": "success", "pending_payment": "warning", "expired": "muted",
}


@register.simple_tag
def status_badge(value, label=None):
    tone = STATUS_TONES.get(str(value), "muted")
    text = gettext(str(label)) if label else gettext(str(value).replace("_", " ").capitalize())
    return format_html('<span class="badge badge-{}">{}</span>', tone, text)


@register.filter
def money(value):
    try:
        n = Decimal(value or 0)
    except Exception:
        return value
    text = f"{n:,.2f}".rstrip("0").rstrip(".") if n % 1 else f"{n:,.0f}"
    return f"{text} ETB"


@register.simple_tag
def avatar(user, extra="", tone=None, style=""):
    """Profile photo if there is one, otherwise coloured initials."""
    from django.utils.html import format_html

    if user is None:
        return format_html('<div class="avatar {}">?</div>', extra)
    photo = getattr(user, "avatar", None)
    if photo:
        try:
            return format_html('<img class="avatar {}" src="{}" alt="" style="object-fit:cover;{}">', extra, photo.url, style)
        except ValueError:
            pass
    return format_html('<div class="avatar {} t{}" style="{}">{}</div>', extra, tone if tone is not None else user.pk,
                       style, initials(getattr(user, "full_name", "")))


@register.filter
def initials(name):
    parts = [p for p in str(name).split() if p]
    return "".join(p[0].upper() for p in parts[:2]) or "?"


@register.filter
def stars(value):
    n = float(value or 0)
    full = int(round(n))
    return "★" * full + "☆" * (5 - full)


@register.filter
def pct(value, total):
    try:
        return round(float(value) * 100 / float(total)) if float(total) else 0
    except (TypeError, ValueError):
        return 0


@register.simple_tag(takes_context=True)
def query(context, **kwargs):
    """Return the current query string with some parameters replaced."""
    params = context["request"].GET.copy()
    for key, value in kwargs.items():
        if value in (None, ""):
            params.pop(key, None)
        else:
            params[key] = value
    encoded = params.urlencode()
    return f"?{encoded}" if encoded else "?"


@register.simple_tag(takes_context=True)
def active(context, *names):
    match = context["request"].resolver_match
    return "active" if match and match.url_name in names else ""


@register.filter
def tone(value):
    try:
        return int(value) % 6
    except (TypeError, ValueError):
        return 0


@register.filter
def cat(category):
    """Category name in the active language (uses the Amharic name when available)."""
    from django.utils.translation import get_language

    if not category:
        return ""
    if (get_language() or "").startswith("am") and getattr(category, "name_am", ""):
        return category.name_am
    return category.name


@register.filter
def is_image(name):
    name = str(name or "").lower().split("?")[0]
    return name.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic"))


@register.filter
def filename(name):
    return str(name or "").rsplit("/", 1)[-1]



@register.filter
def status_label(value):
    """Readable booking status for timelines: on_the_way → On the way (translated)."""
    from apps.bookings.models import Booking

    try:
        return Booking.Status(value).label
    except ValueError:
        return str(value).replace("_", " ").capitalize()


@register.filter
def bank_receipt_link(url):
    """True when a receipt link points to a known bank / wallet receipt site (others are shown as text)."""
    from apps.payments.receipts import provider_for_url

    return bool(url) and bool(provider_for_url(url))


@register.filter
def last_digits(value, n=4):
    """Account numbers shown short: ••4521."""
    text = str(value or "")
    return f"••{text[-int(n):]}" if len(text) > int(n) else text


@register.filter
def check_icon(ok):
    """Icon + tone for one automatic check (True / False / None)."""
    if ok is True:
        return format_html('<ion-icon name="checkmark-circle" style="color:var(--success)"></ion-icon>')
    if ok is False:
        return format_html('<ion-icon name="close-circle-outline" style="color:var(--danger)"></ion-icon>')
    return format_html('<ion-icon name="help-circle-outline" style="color:var(--warning)"></ion-icon>')
