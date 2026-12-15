"""In-app notifications (the app's Inbox) and phone push notifications through Expo.

Every notification carries `link`: the app screen it opens (e.g. "/booking/42"), so tapping it in the Inbox
or on the phone's notification takes the person straight to the right page.
"""
import logging
import threading

import requests
from django.conf import settings
from django.utils import translation
from django.utils.functional import Promise

logger = logging.getLogger(__name__)
EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
ANDROID_CHANNEL = "default"


def link_for(kind, data, user=None):
    """The app screen a notification opens ("" = no page; the Inbox shows the full message)."""
    data = data or {}
    if data.get("link"):
        return str(data["link"])
    if data.get("booking_id"):
        return f"/booking/{data['booking_id']}"
    role = getattr(user, "role", "")
    if kind == "agency":
        if data.get("invitation_id"):
            return "/invitations"
        return "/team" if role == "agency" else "/profile"
    if kind == "membership" or data.get("subscription_id"):
        return "/membership"
    if kind == "verification":
        if data.get("credential_id"):
            return "/credentials"
        return "/team" if role == "agency" else "/profile"
    if kind == "review":
        return "/profile"
    return ""


def _send_expo_push(user_id, token, title, body, data, badge):
    message = {"to": token, "title": title, "body": body, "data": data, "sound": "default", "priority": "high",
               "channelId": ANDROID_CHANNEL}
    if badge is not None:
        message["badge"] = badge
    try:
        res = requests.post(EXPO_PUSH_URL, json=message, timeout=8,
                            headers={"Accept": "application/json", "Accept-Encoding": "gzip, deflate"})
        ticket = (res.json() or {}).get("data") or {}
        if isinstance(ticket, list):
            ticket = ticket[0] if ticket else {}
        if ticket.get("status") == "error":
            error = (ticket.get("details") or {}).get("error", "")
            logger.warning("Expo push rejected for user %s: %s %s", user_id, error, ticket.get("message", ""))
            if error == "DeviceNotRegistered":  # the app was removed or the token changed: stop sending
                from django.contrib.auth import get_user_model

                get_user_model().objects.filter(pk=user_id, push_token=token).update(push_token="")
    except Exception:  # pragma: no cover - network failures must never break a request
        logger.warning("Expo push failed for user %s", user_id, exc_info=True)


# ---------------------------------------------------------------------------------------------- language
LANGUAGES = ("en", "am", "om", "ar")
CURRENCY = {"en": "ETB", "am": "ብር", "om": "Birrii", "ar": "بر"}
NOW = {"en": "now", "am": "አሁን", "om": "amma", "ar": "الآن"}
MONTHS = {
    "en": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    "am": ["ጃንዩ", "ፌብሩ", "ማርች", "ኤፕሪ", "ሜይ", "ጁን", "ጁላይ", "ኦገስ", "ሴፕቴ", "ኦክቶ", "ኖቬም", "ዲሴም"],
    "om": ["Ama", "Gur", "Bit", "Elb", "Cam", "Wax", "Ado", "Hag", "Ful", "Onk", "Sad", "Mud"],
    "ar": ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"],
}


def user_language(user):
    """The language a person reads Degaf in (chosen in the app; Amharic by default)."""
    lang = (getattr(user, "language", "") or "en")[:2]
    return lang if lang in LANGUAGES else "en"


def money(amount):
    """notify() param: "800 ETB" / "800 ብር" / "800 Birrii" / "800 بر", in each reader's language."""
    def render(lang):
        try:
            v = float(amount)
            value = f"{v:,.0f}" if v == int(v) else f"{v:,.2f}"
        except (TypeError, ValueError):
            value = str(amount)
        return f"{value} {CURRENCY.get(lang, 'ETB')}"
    return render


def when(booking):
    """notify() param: "now" or "Dec 15 14:00", in each reader's language."""
    def render(lang):
        if booking.is_asap or not booking.scheduled_date:
            return NOW.get(lang, "now")
        text = f"{MONTHS.get(lang, MONTHS['en'])[booking.scheduled_date.month - 1]} {booking.scheduled_date.day}"
        return text + (f" {booking.scheduled_time:%H:%M}" if booking.scheduled_time else "")
    return render


def word(text):
    """notify() param: a fixed word or phrase that is itself translated (a plan name, a model choice label)."""
    def render(lang):
        if not text:
            return ""
        with translation.override(lang):
            return str(text) if isinstance(text, Promise) else translation.gettext(text)
    return render


def localized(lang, text, params=None):
    """`text` (an English template with %(name)s placeholders) in `lang`, with the params filled in. Params can be
    plain values or the helpers above (money, when, word), which render in the same language."""
    if not text:
        return text or ""
    with translation.override(lang):
        out = translation.gettext(text)
    if params:
        values = {k: (v(lang) if callable(v) else v) for k, v in params.items()}
        try:
            out = out % values
        except (KeyError, ValueError, TypeError):  # a translation with a broken placeholder: fall back to English
            out = text % values
    return out


def notify(user, title, body="", kind="system", data=None, params=None):
    """Store an in-app notification and, when enabled, send a phone push that opens the same page.

    `title` and `body` are English templates; each person gets them in their own language (their app language),
    with `params` filled in, e.g. notify(u, "New review", "You received a %(n)s★ review.", params={"n": 5}).
    """
    from .models import Notification

    lang = user_language(user)
    title, body = localized(lang, title, params), localized(lang, body, params)
    data = dict(data or {})
    link = link_for(kind, data, user)
    if link:
        data["link"] = link
    notification = Notification.objects.create(recipient=user, title=title, body=body, kind=kind, data=data)
    if getattr(settings, "EXPO_PUSH_ENABLED", False) and user.push_token:
        unread = Notification.objects.filter(recipient=user, is_read=False).count()
        payload = {**data, "kind": kind, "notification_id": notification.id, "link": link}
        threading.Thread(
            target=_send_expo_push, args=(user.pk, user.push_token, title, body, payload, unread), daemon=True
        ).start()
    return notification
