"""In-app notifications (the app's Inbox) and phone push notifications through Expo.

Every notification carries `link`: the app screen it opens (e.g. "/booking/42"), so tapping it in the Inbox
or on the phone's notification takes the person straight to the right page.
"""
import logging
import threading

import requests
from django.conf import settings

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


def notify(user, title, body="", kind="system", data=None):
    """Store an in-app notification and, when enabled, send a phone push that opens the same page."""
    from .models import Notification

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
