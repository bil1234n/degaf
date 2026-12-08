"""Thin, well-tested client for the Chapa payment gateway API.

Docs: https://developer.chapa.co
  POST {BASE}/transaction/initialize   -> checkout_url
  GET  {BASE}/transaction/verify/{tx}  -> status of the payment
Webhooks are signed with HMAC-SHA256 using the webhook secret hash.
"""
import hashlib
import hmac
import json
import logging
import re

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


class ChapaError(Exception):
    pass


def config():
    return settings.CHAPA


def is_configured():
    return bool(config()["SECRET_KEY"])


def _headers():
    return {"Authorization": f"Bearer {config()['SECRET_KEY']}", "Content-Type": "application/json"}


def local_phone(phone):
    """Chapa expects Ethiopian numbers as 09XXXXXXXX / 07XXXXXXXX."""
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("251") and len(digits) == 12:
        return "0" + digits[3:]
    if len(digits) == 9 and digits[0] in "79":
        return "0" + digits
    return digits if len(digits) == 10 else ""


def _clean_text(text, limit):
    # Chapa only accepts letters, numbers, hyphens, underscores, spaces and dots here.
    return re.sub(r"[^A-Za-z0-9 ._-]", "", text or "")[:limit].strip()


def initialize(*, tx_ref, amount, user, callback_url, return_url, title="Degaf", description="", currency="ETB",
               subaccount=None):
    if not is_configured():
        raise ChapaError("Chapa is not configured. Add CHAPA_SECRET_KEY to the server .env file.")
    payload = {
        "amount": f"{amount:.2f}",
        "currency": currency,
        "first_name": user.first_name or "Degaf",
        "last_name": user.last_name or "Customer",
        "tx_ref": tx_ref,
        "callback_url": callback_url,
        "return_url": return_url,
        "customization": {"title": _clean_text(title, 16) or "Degaf",
                          "description": _clean_text(description, 50) or "Degaf payment"},
    }
    if subaccount:
        # Split payment: Degaf keeps nothing (flat 0); the professional's bank account gets the rest.
        payload["subaccounts"] = {"id": subaccount, "split_type": "flat", "split_value": 0}
    if user.email:
        payload["email"] = user.email
    phone = local_phone(user.phone)
    if phone:
        payload["phone_number"] = phone
    try:
        response = requests.post(f"{config()['BASE_URL']}/transaction/initialize", json=payload,
                                 headers=_headers(), timeout=config()["TIMEOUT"])
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.exception("Chapa initialize failed for %s", tx_ref)
        raise ChapaError("Could not reach Chapa. Please try again.") from exc
    if response.status_code >= 400 or data.get("status") != "success":
        message = data.get("message")
        if isinstance(message, dict):
            message = "; ".join(f"{k}: {', '.join(v) if isinstance(v, list) else v}" for k, v in message.items())
        raise ChapaError(message or "Chapa rejected the payment request.")
    return data["data"]["checkout_url"], data


def _message(data, fallback):
    message = data.get("message") if isinstance(data, dict) else None
    if isinstance(message, dict):
        message = "; ".join(f"{k}: {', '.join(v) if isinstance(v, list) else v}" for k, v in message.items())
    return message or fallback


def refund(tx_ref, amount=None, reason="Booking cancelled"):
    """Refund a payment (Chapa's own fees are not refunded). POST /refund/{tx_ref}."""
    if not is_configured():
        raise ChapaError("Chapa is not configured.")
    form = {"reason": _clean_text(reason, 100) or "Booking cancelled"}
    if amount is not None:
        form["amount"] = f"{amount:.2f}"
    try:
        response = requests.post(f"{config()['BASE_URL']}/refund/{tx_ref}", data=form,
                                 headers={"Authorization": f"Bearer {config()['SECRET_KEY']}"},
                                 timeout=config()["TIMEOUT"])
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise ChapaError("Could not reach Chapa to refund the payment.") from exc
    if response.status_code >= 400 or data.get("status") != "success":
        raise ChapaError(_message(data, "Chapa did not accept the refund."))
    return data


def banks():
    """Banks and wallets Chapa can pay out to: [{id, name}, ...]."""
    if not is_configured():
        return []
    try:
        response = requests.get(f"{config()['BASE_URL']}/banks", headers=_headers(), timeout=config()["TIMEOUT"])
        data = response.json()
    except (requests.RequestException, ValueError):
        logger.warning("Could not load the Chapa bank list")
        return []
    rows = data.get("data") or []
    return [{"id": str(b.get("id")), "name": b.get("name", "")} for b in rows if isinstance(b, dict) and b.get("id")]


def create_subaccount(*, business_name, account_name, bank_code, account_number):
    """Register the professional's bank account so job payments can be split to them. Returns the subaccount id."""
    if not is_configured():
        raise ChapaError("Chapa is not configured.")
    payload = {
        "business_name": _clean_text(business_name, 60) or "Degaf professional",
        "account_name": account_name, "bank_code": int(bank_code) if str(bank_code).isdigit() else bank_code,
        "account_number": account_number, "split_type": "flat", "split_value": 0,
    }
    try:
        response = requests.post(f"{config()['BASE_URL']}/subaccount", json=payload, headers=_headers(),
                                 timeout=config()["TIMEOUT"])
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise ChapaError("Could not reach Chapa to save the payout account.") from exc
    if response.status_code >= 400 or data.get("status") != "success":
        raise ChapaError(_message(data, "Chapa did not accept the payout account."))
    body = data.get("data")
    sub_id = body if isinstance(body, str) else (body or {}).get("subaccount_id") or (body or {}).get("id")
    if not sub_id:
        raise ChapaError("Chapa did not return a subaccount id.")
    return str(sub_id)


def verify(tx_ref):
    """Return the Chapa verification payload (dict). data.status == 'success' when paid."""
    if not is_configured():
        raise ChapaError("Chapa is not configured.")
    try:
        response = requests.get(f"{config()['BASE_URL']}/transaction/verify/{tx_ref}", headers=_headers(),
                                timeout=config()["TIMEOUT"])
        return response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.exception("Chapa verify failed for %s", tx_ref)
        raise ChapaError("Could not reach Chapa to verify the payment.") from exc


def valid_webhook(raw_body: bytes, headers) -> bool:
    """Accept the webhook if either Chapa signature header matches our secret."""
    secret = config()["WEBHOOK_SECRET"] or config()["SECRET_KEY"]
    if not secret:
        return False
    key = secret.encode()
    x_sig = headers.get("x-chapa-signature") or headers.get("X-Chapa-Signature")
    sig = headers.get("chapa-signature") or headers.get("Chapa-Signature")
    if x_sig:
        candidates = {hmac.new(key, raw_body, hashlib.sha256).hexdigest()}
        try:  # some integrations sign the re-serialised JSON body
            candidates.add(hmac.new(key, json.dumps(json.loads(raw_body)).encode(), hashlib.sha256).hexdigest())
        except ValueError:
            pass
        if any(hmac.compare_digest(x_sig, c) for c in candidates):
            return True
    if sig and hmac.compare_digest(sig, hmac.new(key, key, hashlib.sha256).hexdigest()):
        return True
    return False
