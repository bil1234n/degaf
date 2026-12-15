"""Checking payment proof with the bank or wallet (manual payments).

The customer sends what they have: a reference number, the receipt link, the bank's SMS, a screenshot or a PDF.
We turn that into something the bank can confirm and ask links.et (https://links.et, by Odit) to fetch the
official receipt from the issuing bank / wallet. links.et also compares the receiver and the amount with
what we expect. On top of that we check that the receipt is recent and was never used for another payment.

Each check gives True (passed), False (failed) or None (can't tell – a person looks at it).
"""
import base64
import hashlib
import hmac
import io
import logging
import re
import time
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

# Receipt hosts per provider (links.et provider list) and what a reference alone can do.
PROVIDERS = {
    "telebirr": {"hosts": ("transactioninfo.ethiotelecom.et",), "by_reference": True},
    "cbe": {"hosts": ("apps.cbe.com.et", "mb.cbe.com.et", "mbreciept.cbe.com.et"), "by_reference": True},
    "dashen": {"hosts": ("receipt.dashensuperapp.com", "api.dashensuperapp.com", "receipts.dashenbanksc.com"),
               "by_reference": True},
    "mpesa": {"hosts": ("m-pesabusiness.safaricom.et",), "by_reference": True},
    "boa": {"hosts": ("cs.bankofabyssinia.com",), "by_reference": False},  # the slip reference alone won't resolve
    "awash": {"hosts": ("awashpay.awashbank.com",), "by_reference": False},
    "cbebirr": {"hosts": ("cbepay1.cbe.com.et", "cbepay2.cbe.com.et"), "by_reference": False},
    "zemen": {"hosts": ("share.zemenbank.com",), "by_reference": False},
    "amhara": {"hosts": ("receipt.amharabank.com.et", "transaction.amharabank.com.et"), "by_reference": False},
    "coop": {"hosts": ("receipt.ebirr.com",), "by_reference": False},
    "oromia": {"hosts": ("obinfo.oromiabank.com",), "by_reference": False},
    "berhan": {"hosts": ("transactioninfo.berhanonline.et",), "by_reference": False},
    "abay": {"hosts": ("abaymobile.com.et",), "by_reference": False},
    "ahadu": {"hosts": ("receipt.ahadubank.com",), "by_reference": False},
    "zamzam": {"hosts": ("receipt.zamzambank.com.et",), "by_reference": False},
    "siinqee": {"hosts": ("receipts.siinqeebank.com",), "by_reference": False},
    "other": {"hosts": (), "by_reference": False},
}
HOST_TO_PROVIDER = {host: key for key, info in PROVIDERS.items() for host in info["hosts"]}

URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.I)
CBE_FT_RE = re.compile(r"\bFT[A-Z0-9]{8,12}\b", re.I)
TOKEN_RE = re.compile(r"\b[A-Z0-9][A-Z0-9-]{5,40}\b", re.I)
OK_STATUSES = {"", "completed", "complete", "success", "successful", "approved", "paid", "settled"}


def api_key():
    return (getattr(settings, "LINKS_ET_API_KEY", "") or "").strip()


def configured():
    return bool(api_key())


def digits(value):
    return re.sub(r"\D", "", value or "")


def normalize_reference(value):
    return re.sub(r"[\s]", "", (value or "")).upper()[:120]


def provider_for_url(url):
    host = (urlparse(url).hostname or "").lower()
    return HOST_TO_PROVIDER.get(host)


def extract(text, provider=""):
    """Find a receipt link or a reference in what the customer pasted (a reference, a link or a whole SMS).

    Returns (url, reference): the first known receipt link, else the most likely reference.
    """
    text = (text or "").strip()
    if not text:
        return "", ""
    for match in URL_RE.findall(text):
        url = match.rstrip(".,;")
        if provider_for_url(url):
            return url, ""
    urls = URL_RE.findall(text)
    if urls and len(text) <= len(urls[0]) + 2:
        return urls[0].rstrip(".,;"), ""  # a link from an unknown host: kept for a person to open
    if provider in ("cbe", "") and (ft := CBE_FT_RE.search(text)):
        return "", ft.group(0).upper()
    words = [w for w in TOKEN_RE.findall(text) if re.search(r"\d", w)]
    if not words:
        return "", ""
    # In an SMS the reference is the longest code made of letters and digits ("CHQ0FJ403O", "FT24…").
    mixed = [w for w in words if re.search(r"[A-Za-z]", w)]
    return "", normalize_reference(max(mixed or words, key=len))


def receipt_url_for(provider, reference, receiver_account=""):
    """Build the official receipt link from a reference when the provider allows it."""
    ref = normalize_reference(reference)
    if not ref:
        return ""
    if provider == "cbe" and CBE_FT_RE.fullmatch(ref):
        suffix = digits(receiver_account)[-8:]  # CBE FT references need the last 8 digits of an account
        return f"https://apps.cbe.com.et:100/?id={ref}{suffix}" if len(suffix) == 8 else ""
    if provider == "dashen":
        return f"https://receipt.dashensuperapp.com/receipt/{ref}"
    if provider == "mpesa":
        return f"https://m-pesabusiness.safaricom.et/api/receipt/getReceipt?trxNo={ref}"
    return ""


def pdf_text(file_obj, limit=6000):
    """Text of a PDF receipt (first pages) – used to find the reference or link inside it."""
    try:
        from pypdf import PdfReader

        pos = file_obj.tell() if hasattr(file_obj, "tell") else None
        reader = PdfReader(file_obj)
        text = "\n".join((page.extract_text() or "") for page in reader.pages[:3])
        if pos is not None:
            file_obj.seek(pos)
        return text[:limit]
    except Exception:  # noqa: BLE001 - a broken PDF just means "check by hand"
        logger.info("Could not read a PDF receipt", exc_info=True)
        return ""


def to_amount(value):
    """'1,400.00 Birr', '100 ETB', 1400 → Decimal('1400.00') (None when unknown)."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float, Decimal)):
        return Decimal(str(value)).quantize(Decimal("0.01"))
    found = re.search(r"\d[\d,]*(?:\.\d+)?", str(value))
    if not found:
        return None
    try:
        return Decimal(found.group(0).replace(",", "")).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


DATE_FORMATS = ("%d-%m-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M", "%d/%m/%Y %H:%M",
                "%m/%d/%Y, %I:%M:%S %p", "%m/%d/%Y %I:%M:%S %p", "%d-%b-%Y %H:%M", "%d %b %Y %H:%M", "%Y-%m-%d",
                "%d-%m-%Y", "%d/%m/%Y")


def to_datetime(value):
    if not value:
        return None
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
        for fmt in DATE_FORMATS:
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    return parsed if timezone.is_aware(parsed) else timezone.make_aware(parsed)


# Receipt fields by links.et `receipt.source` (switch on the source, not the host).
FIELDS = {
    "telebirr-html": ("settledAmount", "payerName", "creditedPartyName", "creditedPartyAccountNo", "receiptNo",
                      "paymentDate", "transactionStatus"),
    "cbe-pdf": ("transferredAmount", "payerName", "receiverName", "receiverAccount", "reference", "paymentDate", None),
    "mb-json": ("transferredAmount", "payerName", "receiverName", "receiverAccount", "reference", "paymentDate",
                "status"),
    "zemen-pdf": ("settledAmount", "payerName", "recipientName", "recipientAccount", "reference", "date",
                  "transactionStatus"),
    "boa-json": ("transferredAmount", None, "receiverName", "receiverAccount", "transactionReference",
                 "transactionDate", "upstreamStatus"),
    "mpesa-pdf": ("settledAmount", "payerName", "receiverName", "receiverNumber", "transactionId", "transactionDate",
                  None),
}
GENERIC = {
    "amount": ("settledAmount", "transferredAmount", "amount", "totalPaidAmount", "totalAmount", "total"),
    "sender": ("payerName", "senderName", "sender", "customerName"),
    "receiver": ("receiverName", "creditedPartyName", "recipientName", "beneficiaryName", "receiver"),
    "account": ("receiverAccount", "creditedPartyAccountNo", "recipientAccount", "beneficiaryAccount",
                "receiverNumber"),
    "reference": ("reference", "receiptNo", "transactionId", "transactionReference", "referenceNumber",
                  "receiptNumber"),
    "date": ("paymentDate", "transactionDate", "transactionTime", "date", "timestamp"),
    "status": ("transactionStatus", "status", "upstreamStatus"),
}


def receipt_fields(receipt):
    """Normalise a links.et receipt into amount / sender / receiver / account / reference / date / status."""
    receipt = dict(receipt or {})
    if isinstance(receipt.get("transaction"), dict):  # awash-html keeps its fields under `transaction`
        receipt = {**receipt, **receipt["transaction"]}
    known = FIELDS.get(receipt.get("source", ""))
    keys = ("amount", "sender", "receiver", "account", "reference", "date", "status")
    out = {}
    for i, key in enumerate(keys):
        value = receipt.get(known[i]) if known and known[i] else None
        if value in (None, ""):
            value = next((receipt.get(k) for k in GENERIC[key] if receipt.get(k) not in (None, "")), None)
        out[key] = value
    out["amount"] = to_amount(out["amount"])
    for key in ("sender", "receiver", "account", "reference", "date", "status"):
        out[key] = "" if out[key] is None else str(out[key])[:120]
    return out


RUNNING = ("queued", "running", "processing", "pending")
# Words in links.et errors that say "the bank / the service had a problem", not "this receipt is wrong".
TRANSIENT = re.compile(r"\b(time[ds]?[ _]?out|unavailable|upstream|busy|rate[ _]?limit\w*|overload\w*|temporar\w*|"
                       r"network|internal|try again|maintenance)\b")


def _waiting_id(data):
    """The requestId to ask again with when links.et (or the bank behind it) is still working, else None."""
    upstream = data.get("upstream") if isinstance(data.get("upstream"), dict) else {}
    inner = upstream.get("result") if isinstance(upstream.get("result"), dict) else {}
    for level in (data, upstream, inner):
        if str(level.get("processingStatus") or "").lower() in RUNNING:
            return str(level.get("requestId") or inner.get("requestId") or upstream.get("requestId")
                       or data.get("requestId") or "")
    return None


def _transient(error):
    """The error text when a finished check failed because of the bank or links.et itself (a person checks it)."""
    if not error:
        return ""
    code = str(error.get("code") or "") if isinstance(error, dict) else ""
    message = str(error.get("message") or "") if isinstance(error, dict) else str(error)
    status = error.get("status") if isinstance(error, dict) else None
    words = f"{code} {message}".lower().replace("_", " ")
    if (isinstance(status, int) and status >= 500) or TRANSIENT.search(words):
        return f"{code} {message}".strip() or "The bank didn't answer"
    return ""


def interpret(status_code, data, reason=""):
    """links.et's answer (to a call, a poll or a webhook) → {"state": "done" | "queued" | "error", ...}."""
    data = data if isinstance(data, dict) else {}
    if status_code in (200, 202):
        waiting = _waiting_id(data)
        if waiting is not None or status_code == 202:
            return {"state": "queued", "request_id": waiting or str(data.get("requestId") or ""), "data": data}
        upstream = data.get("upstream") if isinstance(data.get("upstream"), dict) else {}
        result = upstream.get("result") if isinstance(upstream.get("result"), dict) else data
        if not result.get("ok") and str(result.get("processingStatus") or "").lower() == "failed":
            problem = _transient(result.get("error"))
            if problem:
                return {"state": "error", "error": problem[:120], "code": "bank_unavailable"}
        return {"state": "done", "data": data}
    err = data.get("error")
    code = err.get("code") if isinstance(err, dict) else ""
    message = err.get("message") if isinstance(err, dict) else (err or reason)
    # 400 without a code is "bad link or the bank was busy"; treat it like a receipt that wasn't found.
    if status_code == 400 and not code:
        return {"state": "done", "data": {"ok": False, "error": message or "Receipt not found"}}
    return {"state": "error", "error": f"{status_code} {code or ''} {message or ''}".strip(), "code": code or ""}


def new_key():
    return f"degaf-{uuid.uuid4()}"


class LinksEt:
    """Small client for the links.et API (https://links.et/docs)."""

    def __init__(self):
        self.base = getattr(settings, "LINKS_ET_URL", "https://links.et").rstrip("/")
        self.key = api_key()
        self.wait_ms = int(getattr(settings, "LINKS_ET_WAIT_MS", 8000))
        self.image_timeout = int(getattr(settings, "LINKS_ET_IMAGE_TIMEOUT", 25))

    def _headers(self, idempotency_key=None):
        # links.et answers a repeated Idempotency-Key with the first call's answer (no second check, no second
        # charge), so the same key is used again only to collect the answer of a call that timed out.
        return {"x-api-key": self.key, "content-type": "application/json",
                "Idempotency-Key": idempotency_key or new_key()}

    def _call(self, method, path, body=None, timeout=None, idempotency_key=None):
        try:
            res = requests.request(method, f"{self.base}{path}", json=body, headers=self._headers(idempotency_key),
                                   timeout=timeout or (self.wait_ms / 1000 + 8))
        except requests.RequestException as exc:
            # No answer: the check may still be running at links.et (it then calls our webhook).
            return {"state": "error", "error": f"Verification service unreachable: {exc.__class__.__name__}",
                    "network": True}
        try:
            data = res.json()
        except ValueError:
            data = {}
        out = interpret(res.status_code, data, res.reason)
        if out["state"] == "error":
            logger.warning("links.et %s %s -> %s %s", method, path, res.status_code, out.get("code", ""))
        return out

    def verify(self, url="", reference="", image_b64="", expect=None, webhook_url="", idempotency_key=None,
               timeout=None):
        """Ask links.et to check a receipt link, a reference or a screenshot. With `webhook_url` links.et also
        sends the result there – that's how an answer slower than our wait still arrives."""
        expect = {k: v for k, v in (expect or {}).items() if v not in (None, "")}
        if image_b64:
            body = {"images": [{"imageBase64": image_b64}]}
            path, timeout = "/api/verify-image", timeout or self.image_timeout
        else:
            body = {"url": url} if url else {"reference": reference}
            body["waitMs"] = self.wait_ms
            path = "/api/verify"
        if expect:
            body["expect"] = expect
        if webhook_url:
            body["webhookUrl"] = webhook_url
        return self._call("POST", path, body, timeout=timeout, idempotency_key=idempotency_key)

    def poll(self, request_id):
        return self._call("GET", f"/api/verify/{request_id}")


WEBHOOK_SECRET_CACHE = "links-et-webhook-secret"


def webhook_secret(fresh=False):
    """The secret links.et signs its webhooks with: from the settings, else asked from links.et (and kept)."""
    secret = getattr(settings, "LINKS_ET_WEBHOOK_SECRET", "")
    if secret:
        return secret
    if not fresh:
        secret = cache.get(WEBHOOK_SECRET_CACHE)
        if secret:
            return secret
    client = LinksEt()
    if not client.key:
        return ""
    try:
        res = requests.get(f"{client.base}/api/webhooks/secret", headers={"x-api-key": client.key}, timeout=8)
        secret = str((res.json() or {}).get("secret") or "") if res.status_code == 200 else ""
    except (requests.RequestException, ValueError, AttributeError):
        secret = ""
    if secret:
        cache.set(WEBHOOK_SECRET_CACHE, secret, 6 * 3600)
    return secret


def signature_ok(raw_body, header, secret, now=None, tolerance=300):
    """Links-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "t." + raw body, keyed with the whole secret>."""
    if not (secret and header):
        return False
    stamp, signatures = "", []
    for part in header.split(","):
        name, _, value = part.strip().partition("=")
        if name == "t":
            stamp = value
        elif name == "v1" and value:
            signatures.append(value)
    if not (stamp.isdigit() and signatures):
        return False
    if abs((now if now is not None else time.time()) - int(stamp)) > tolerance:
        return False  # an old (replayed) message
    expected = hmac.new(secret.encode(), stamp.encode() + b"." + raw_body, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in signatures)


def valid_webhook(raw_body, header):
    """True when links.et signed this body. The secret is asked again once in case it was replaced."""
    if signature_ok(raw_body, header, webhook_secret()):
        return True
    if getattr(settings, "LINKS_ET_WEBHOOK_SECRET", ""):
        return False
    return signature_ok(raw_body, header, webhook_secret(fresh=True))


def check_connection():
    """(ok, message) for the console's "Test links.et" button. Sends an empty request – no receipt, so no bank
    is asked and nothing counts as a check: links.et answers 401 when it refuses the key, a validation error when
    it accepts it."""
    client = LinksEt()
    if not client.key:
        return False, "LINKS_ET_API_KEY is not set on this server. Add it to the server settings (on Vercel: " \
                      "Settings → Environment Variables), then redeploy so the server picks it up."
    try:
        res = requests.post(f"{client.base}/api/verify", json={}, headers=client._headers(), timeout=15)
    except requests.RequestException as exc:
        return False, f"This server can't reach links.et ({exc.__class__.__name__}). Try again in a minute."
    try:
        err = (res.json() or {}).get("error")
    except ValueError:
        err = None
    code = err.get("code", "") if isinstance(err, dict) else ""
    if res.status_code in (401, 403):
        return False, f"links.et refused the key ({res.status_code} {code}".strip() + "). Copy it again from " \
                      "links.et → Your keys (no spaces or line breaks), save it and redeploy."
    if res.status_code >= 500:
        return False, f"links.et is having problems right now ({res.status_code}). Try again later."
    return True, f"links.et accepted the key {client.key[:14]}… – receipts are checked automatically."


def image_base64(file_obj, max_bytes=3_600_000):
    """Base64 JPEG/PNG of a screenshot, converted and shrunk to fit links.et's limits (5 MB base64)."""
    file_obj.seek(0)
    raw = file_obj.read()
    file_obj.seek(0)
    jpeg_or_png = raw[:3] == b"\xff\xd8\xff" or raw.startswith(b"\x89PNG")
    if len(raw) > max_bytes or not jpeg_or_png:
        try:
            from PIL import Image

            img = Image.open(io.BytesIO(raw)).convert("RGB")
            img.thumbnail((2000, 2000))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=82)
            raw = buf.getvalue()
        except Exception:  # noqa: BLE001
            return ""
    return base64.b64encode(raw).decode()


def check(key, ok, detail=""):
    return {"key": key, "ok": ok, "detail": detail[:200]}


def evaluate(payload, expected_amount, not_before, duplicate_of=None):
    """Turn a finished links.et answer into checks and the receipt's details.

    Returns (status, checks, fields) where status is verified / review / failed.
    """
    data = payload or {}
    result = data
    if isinstance(data.get("upstream"), dict):  # /api/verify-image
        result = data["upstream"].get("result") or {}
    receipt = result.get("receipt") or {}
    genuine = bool(result.get("ok")) and bool(receipt)
    checks = []
    fields = receipt_fields(receipt) if genuine else {}
    if not genuine:
        reason = result.get("error") or data.get("error") or "The bank didn't confirm this receipt."
        if isinstance(reason, dict):
            reason = reason.get("message") or "The bank didn't confirm this receipt."
        checks.append(check("genuine", False, str(reason)))
        return "failed", checks, fields
    checks.append(check("genuine", True, "Receipt confirmed by the bank / wallet"))

    receiver = data.get("receiverCheck") or result.get("receiverCheck") or {}
    match = receiver.get("match") if receiver else None
    shown = ", ".join(v for v in (fields.get("receiver"), fields.get("account")) if v)
    checks.append(check("receiver", match,
                        f"Paid to {shown}" if match else
                        (f"Paid to someone else ({shown})" if match is False else f"Receiver on receipt: {shown or '—'}")))

    amount_check = data.get("amountCheck") or result.get("amountCheck") or {}
    paid = to_amount(amount_check.get("paid")) if amount_check.get("paid") is not None else fields.get("amount")
    if paid is None:
        checks.append(check("amount", None, "The receipt doesn't show the amount clearly"))
    elif paid + Decimal("0.01") >= expected_amount:
        checks.append(check("amount", True, f"{paid} ETB received (needed {expected_amount} ETB)"))
    else:
        checks.append(check("amount", False, f"Only {paid} ETB paid – {expected_amount} ETB needed"))

    status_text = (fields.get("status") or "").strip().lower()
    if status_text and status_text not in OK_STATUSES:
        checks.append(check("status", False, f"Transaction status: {fields['status']}"))

    when = to_datetime(fields.get("date"))
    if when is None:
        checks.append(check("date", None, f"Date on receipt: {fields.get('date') or '—'}"))
    elif not_before and when < not_before - timedelta(hours=12):
        checks.append(check("date", False, f"Paid on {when:%d %b %Y}, before this booking was made"))
    else:
        checks.append(check("date", True, f"Paid on {when:%d %b %Y %H:%M}"))

    if duplicate_of:
        checks.append(check("unique", False, f"This receipt was already used for payment #{duplicate_of}"))
    else:
        checks.append(check("unique", True, "Not used for any other Degaf payment"))
    history = result.get("history") or data.get("history") or {}
    if history.get("checkedBefore"):
        checks.append(check("history", None, f"Checked {history.get('previousChecks', 1)} time(s) before"))

    if any(c["ok"] is False for c in checks):
        return "failed", checks, fields
    if any(c["ok"] is None for c in checks if c["key"] != "history"):
        return "review", checks, fields
    return "verified", checks, fields
