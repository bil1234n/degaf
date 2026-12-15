"""Manual payments: pay by transfer, send the proof, checked with the bank (links.et, simulated here) and
confirmed by whoever received the money."""
import hashlib
import hmac
import json
import tempfile
import time
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import requests
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.accounts.models import User
from apps.bookings import services as booking_services
from apps.bookings.models import Booking
from apps.core.tests_utils import PlatformTestCase
from apps.notifications.models import Notification
from apps.notifications.services import localized, user_language

from . import manual, receipts
from .models import ManualPayment, Payment, PaymentAccount

JOB = {"latitude": 9.0102, "longitude": 38.7631}
KEY = {"LINKS_ET_API_KEY": "vk_live_test", "LINKS_ET_URL": "https://links.test", "LINKS_ET_WAIT_MS": 1000}


class FakeRes:
    def __init__(self, status, data):
        self.status_code, self._data, self.reason = status, data, "x"

    def json(self):
        return self._data


def receipt(amount="750.00", receiver="Degaf PLC", account="1000123456789", ref="CHQ0FJ403O", when=None,
            match=True, source="telebirr-html"):
    when = when or timezone.localtime()
    paid = Decimal(amount)
    return {
        "ok": True, "providerKey": "telebirr", "resolvedUrl": "https://secret.example/receipt", "error": None,
        "cached": False,
        "receipt": {"source": source, "payerName": "Sara K", "creditedPartyName": receiver,
                    "creditedPartyAccountNo": account, "receiptNo": ref, "paymentDate": when.strftime("%d-%m-%Y %H:%M:%S"),
                    "settledAmount": f"{amount} Birr", "transactionStatus": "Completed"},
        "history": {"scope": "account", "checkedBefore": False, "previousChecks": 0},
        "receiverCheck": {"match": match, "account": "match" if match else "mismatch", "name": "match",
                          "receiver": {"name": receiver, "account": account}},
        "amountCheck": {"match": True, "result": "exact", "paid": float(paid)},
    }


def no_network(*args, **kwargs):
    raise __import__("requests").ConnectionError("offline in tests")


@override_settings(DEBUG=True, CHAPA_TEST_MODE=True, MEDIA_ROOT=tempfile.mkdtemp())
@mock.patch("apps.core.routing.requests.get", side_effect=no_network)
class ManualPaymentTests(PlatformTestCase):
    def setUp(self):
        self.commission(booking_fee_percent=Decimal("5"))
        self.customer = self.make_customer()
        self.worker = self.make_worker(rate="15000", price_unit="job")
        self.staff = User.objects.create_user(phone="+251900000009", password="x", first_name="Admin",
                                              role=User.Role.ADMIN, is_staff=True)
        self.degaf_telebirr = PaymentAccount.objects.create(provider="telebirr", account_name="Degaf PLC",
                                                            account_number="0911000000")
        self.degaf_cbe = PaymentAccount.objects.create(provider="cbe", account_name="Degaf PLC",
                                                       account_number="1000123456789")

    def accepted(self):
        self.login(self.customer)
        payload = self.booking_payload(self.worker, estimated_units="1", location_source="gps", **JOB)
        bid = self.client.post("/api/v1/bookings/", payload, format="json").data["id"]
        self.login(self.worker.user)
        self.client.post(f"/api/v1/bookings/{bid}/accept/", {}, format="json")
        return bid

    def send(self, bid, account, purpose="booking_fee", secure=False, **extra):
        self.login(self.customer)
        return self.client.post("/api/v1/manual-payments/", {"purpose": purpose, "booking": bid,
                                                             "account": account.id, **extra}, format="multipart",
                                secure=secure)

    def options(self, bid, purpose="booking_fee"):
        self.login(self.customer)
        return self.client.get("/api/v1/manual-payments/options/", {"purpose": purpose, "booking": bid}).data

    def hook(self, path, raw, secret="whsec_test"):
        """links.et calling our webhook: Links-Signature t=<unix>,v1=<HMAC-SHA256 of "t." + body>."""
        stamp = int(time.time())
        sig = hmac.new(secret.encode(), f"{stamp}.".encode() + raw, hashlib.sha256).hexdigest()
        return self.client.post(path, data=raw, content_type="application/json",
                                HTTP_LINKS_SIGNATURE=f"t={stamp},v1={sig}")

    def age(self, mp, seconds):
        """Make a pending check look `seconds` older."""
        mp.refresh_from_db()
        info = dict(mp.verification)
        back = lambda value: (parse_datetime(value) - timedelta(seconds=seconds)).isoformat()  # noqa: E731
        info["pending"] = {**info["pending"], "since": back(info["pending"]["since"]),
                           "asked": back(info["pending"]["asked"])}
        ManualPayment.objects.filter(pk=mp.pk).update(verification=info,
                                                      verify_polled_at=timezone.now() - timedelta(seconds=seconds))

    # ------------------------------------------------------------------ booking fee → Degaf
    @override_settings(**KEY)
    def test_fee_by_telebirr_checked_then_confirmed_by_degaf(self, _get):
        bid = self.accepted()
        self.login(self.customer)
        opts = self.client.get("/api/v1/manual-payments/options/", {"purpose": "booking_fee", "booking": bid}).data
        self.assertEqual((opts["payee"], Decimal(opts["amount"])), ("degaf", Decimal("750.00")))
        self.assertEqual({a["provider"] for a in opts["accounts"]}, {"telebirr", "cbe"})
        self.assertTrue(opts["verification"])

        calls = []
        with mock.patch("apps.payments.receipts.requests.request",
                        side_effect=lambda m, url, json=None, **kw: calls.append((url, json)) or FakeRes(200, receipt())):
            res = self.send(bid, self.degaf_telebirr, proof="Dear customer, you have paid ETB 750.00 ... "
                                                            "Your transaction number is CHQ0FJ403O. Thank you")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["status"], "verified", res.data["checks"])
        self.assertEqual(calls[0][0], "https://links.test/api/verify")
        self.assertEqual(calls[0][1]["reference"], "CHQ0FJ403O")  # found inside the SMS
        self.assertEqual(calls[0][1]["expect"], {"amount": 750.0, "receiverAccount": "0911000000",
                                                 "receiverName": "Degaf PLC"})
        self.assertEqual({c["key"]: c["ok"] for c in res.data["checks"]},
                         {"genuine": True, "receiver": True, "amount": True, "date": True, "unique": True})
        mp = ManualPayment.objects.get(pk=res.data["id"])
        self.assertNotIn("resolvedUrl", str(mp.verification))  # receipt links are credentials: not stored
        # Not booked until Degaf confirms the money arrived; the booking doesn't expire meanwhile.
        self.assertEqual(Booking.objects.get(pk=bid).status, "awaiting_payment")
        Booking.objects.filter(pk=bid).update(accepted_at=timezone.now() - timedelta(hours=3))
        self.assertEqual(booking_services.expire_unpaid(force=True), 0)
        self.login(self.worker.user)  # the professional can't confirm Degaf's money
        self.assertEqual(self.client.post(f"/api/v1/manual-payments/{mp.id}/confirm/").status_code, 404)
        self.login(self.staff)
        res = self.client.post(f"/api/v1/manual-payments/{mp.id}/confirm/")
        self.assertEqual(res.data["status"], "confirmed")
        booking = Booking.objects.get(pk=bid)
        self.assertEqual((booking.status, booking.fee_status), ("accepted", "paid"))
        pay = Payment.objects.get(manual_payment=mp)
        self.assertEqual((pay.provider, pay.method, pay.status, pay.provider_reference),
                         ("manual", "telebirr", "success", "CHQ0FJ403O"))

    @override_settings(**KEY)
    def test_cbe_reference_link_built_with_receiver_account(self, _get):
        bid = self.accepted()
        calls = []
        ok = receipt(source="cbe-pdf", ref="FT24123ABCD9")
        with mock.patch("apps.payments.receipts.requests.request",
                        side_effect=lambda m, url, json=None, **kw: calls.append(json) or FakeRes(200, ok)):
            res = self.send(bid, self.degaf_cbe, proof="ft24123abcd9")
        self.assertEqual(calls[0]["url"], "https://apps.cbe.com.et:100/?id=FT24123ABCD923456789")
        self.assertEqual(res.data["status"], "verified")

    @override_settings(**KEY, MANUAL_PAYMENT_MAX_TRIES=10)
    def test_fraud_checks(self, _get):
        bid = self.accepted()
        cases = [
            (receipt(amount="500.00", ref="CHQ0FJ4XX1") | {"amountCheck": {"match": False, "result": "under", "paid": 500}},
             "amount"),
            (receipt(match=False, receiver="Someone Else", ref="CHQ0FJ4XX2"), "receiver"),
            (receipt(when=timezone.now() - timedelta(days=20), ref="CHQ0FJ4XX3"), "date"),
            ({"ok": False, "error": "Receipt not found", "receipt": None}, "genuine"),
        ]
        for i, (data, failed) in enumerate(cases, start=1):
            with mock.patch("apps.payments.receipts.requests.request", return_value=FakeRes(200, data)):
                res = self.send(bid, self.degaf_telebirr, proof=f"CHQ0FJ4XX{i}")
            self.assertEqual(res.data["status"], "failed", failed)
            self.assertFalse(next(c for c in res.data["checks"] if c["key"] == failed)["ok"], failed)
        # A receipt already used for an accepted payment can't be used again.
        with mock.patch("apps.payments.receipts.requests.request", return_value=FakeRes(200, receipt())):
            first = self.send(bid, self.degaf_telebirr, proof="CHQ0FJ403O").data
        self.assertEqual(first["status"], "verified")
        self.login(self.customer)
        res = self.send(bid, self.degaf_telebirr, proof="CHQ0FJ403O")
        self.assertEqual(res.status_code, 400)  # one open payment at a time
        ManualPayment.objects.filter(pk=first["id"]).update(status="confirmed")
        other = self.accepted()
        with mock.patch("apps.payments.receipts.requests.request") as call:
            res = self.send(other, self.degaf_telebirr, proof="CHQ0FJ403O")
        call.assert_not_called()  # caught before asking the bank
        self.assertEqual(res.data["status"], "failed")
        self.assertEqual(res.data["checks"][0]["key"], "unique")

    @override_settings(**KEY)
    def test_screenshot_and_slow_bank(self, _get):
        bid = self.accepted()
        png = SimpleUploadedFile("shot.png", b"\x89PNG\r\n\x1a\n" + b"0" * 200, content_type="image/png")
        calls = []

        def fake(method, url, json=None, **kw):
            calls.append((method, url, json))
            if url.endswith("/api/verify-image"):
                return FakeRes(202, {"processingStatus": "queued", "requestId": "req-1"})
            return FakeRes(200, {"upstream": {"result": receipt()}, "receiverCheck": receipt()["receiverCheck"],
                                 "amountCheck": receipt()["amountCheck"]})

        with mock.patch("apps.payments.receipts.requests.request", side_effect=fake):
            res = self.send(bid, self.degaf_telebirr, file=png)
            self.assertEqual(res.data["status"], "checking")
            self.assertTrue(calls[0][2]["images"][0]["imageBase64"])
            ManualPayment.objects.filter(pk=res.data["id"]).update(verify_polled_at=timezone.now() - timedelta(minutes=1))
            res = self.client.get(f"/api/v1/manual-payments/{res.data['id']}/")
        self.assertEqual(calls[-1][:2], ("GET", "https://links.test/api/verify/req-1"))
        self.assertEqual(res.data["status"], "verified")
        self.assertEqual(res.data["file_kind"], "image")

    def test_without_key_a_person_checks(self, _get):
        bid = self.accepted()
        res = self.send(bid, self.degaf_cbe, proof="FT24123ABCD9", note="Paid from my CBE app")
        self.assertEqual(res.data["status"], "review")
        self.login(self.staff)
        mp_id = res.data["id"]
        self.login(self.customer)
        res = self.client.post(f"/api/v1/manual-payments/{mp_id}/recheck/")
        self.assertEqual(res.status_code, 400)  # each bank check costs: customers can't repeat it, a person checks
        self.login(self.staff)
        res = self.client.post(f"/api/v1/manual-payments/{mp_id}/reject/", {"reason": "No money arrived"})
        self.assertEqual(res.data["status"], "rejected")
        title = localized(user_language(self.customer), "Payment not confirmed")  # in the customer's language
        self.assertTrue(Notification.objects.filter(recipient=self.customer, title=title).exists())
        res = self.send(bid, self.degaf_cbe, proof="FT24123ABCD8")  # can send again after a rejection
        self.assertEqual(res.status_code, 201)

    def test_pdf_receipt_reference_is_read(self, _get):
        bid = self.accepted()
        pdf = SimpleUploadedFile("receipt.pdf", minimal_pdf("Reference No. FT24999XYZ12 Amount 750.00"),
                                 content_type="application/pdf")
        res = self.send(bid, self.degaf_cbe, file=pdf)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual((res.data["file_kind"], res.data["reference"]), ("pdf", "FT24999XYZ12"))

    def test_receipt_alone_is_enough(self, _get):
        # No reference typed: the screenshot (or a PDF without a readable reference) goes to a person, who confirms.
        bid = self.accepted()
        png = SimpleUploadedFile("shot.png", b"\x89PNG\r\n\x1a\n" + b"0" * 200, content_type="image/png")
        res = self.send(bid, self.degaf_cbe, file=png)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual((res.data["status"], res.data["file_kind"], res.data["reference"]), ("review", "image", ""))
        self.assertTrue(res.data["receipt_file_url"])
        self.login(self.staff)
        res = self.client.post(f"/api/v1/manual-payments/{res.data['id']}/confirm/")
        self.assertEqual(res.data["status"], "confirmed")
        self.assertEqual(Booking.objects.get(pk=bid).fee_status, "paid")

        other = self.accepted()
        pdf = SimpleUploadedFile("receipt.pdf", minimal_pdf("Thank you for banking with us"), content_type="application/pdf")
        res = self.send(other, self.degaf_cbe, file=pdf)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual((res.data["status"], res.data["file_kind"], res.data["reference"]), ("review", "pdf", ""))

    # ------------------------------------------------------------------ job price → the professional
    @override_settings(**KEY)
    def test_job_paid_to_professional_confirmed_by_professional(self, _get):
        bid = self.accepted()
        self.login(self.staff)
        with mock.patch("apps.payments.receipts.requests.request", return_value=FakeRes(200, receipt())):
            fee = self.send(bid, self.degaf_telebirr, proof="CHQ0FJ403O").data
        self.login(self.staff)
        self.client.post(f"/api/v1/manual-payments/{fee['id']}/confirm/")
        booking = Booking.objects.get(pk=bid)
        for step in ("on_the_way", "in_progress", "completed"):
            booking = booking_services.transition(booking, self.worker.user, step)
        self.assertEqual(booking.status, "payment_due")

        self.login(self.customer)  # no accounts yet
        opts = self.client.get("/api/v1/manual-payments/options/", {"purpose": "booking", "booking": bid}).data
        self.assertEqual((opts["payee"], opts["accounts"]), ("professional", []))
        self.login(self.worker.user)
        res = self.client.post("/api/v1/payment-accounts/", {"provider": "telebirr", "account_name": "Dawit",
                                                             "account_number": "12345"}, format="json")
        self.assertEqual(res.status_code, 400)  # a wallet needs a phone number
        res = self.client.post("/api/v1/payment-accounts/", {"provider": "dashen", "account_name": "Dawit B",
                                                             "account_number": "5015 3333 4444"}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        account = PaymentAccount.objects.get(pk=res.data["id"])
        self.assertEqual(account.account_number, "501533334444")

        calls = []
        job = receipt(amount="14250.00", receiver="Dawit B", account="501533334444", ref="DSH123456789",
                      source="dashen-html")
        with mock.patch("apps.payments.receipts.requests.request",
                        side_effect=lambda m, url, json=None, **kw: calls.append(json) or FakeRes(200, job)):
            res = self.send(bid, account, purpose="booking", proof="DSH123456789")
        self.assertEqual(calls[0]["url"], "https://receipt.dashensuperapp.com/receipt/DSH123456789")
        self.assertEqual(res.data["status"], "verified", res.data["checks"])
        title = localized(user_language(self.worker.user), "Did you receive this payment?")
        self.assertTrue(Notification.objects.filter(recipient=self.worker.user, title=title).exists())
        self.login(self.customer)
        self.assertEqual(self.client.post(f"/api/v1/manual-payments/{res.data['id']}/confirm/").status_code, 403)
        self.login(self.worker.user)
        mine = self.client.get("/api/v1/manual-payments/", {"booking": bid}).data["results"]
        self.assertTrue(mine[0]["can_confirm"])
        res = self.client.post(f"/api/v1/manual-payments/{res.data['id']}/confirm/")
        self.assertEqual(res.data["status"], "confirmed")
        booking = Booking.objects.get(pk=bid)
        self.assertEqual((booking.status, booking.payment_status, booking.payment_method),
                         ("completed", "paid", "bank_transfer"))
        self.assertFalse(Payment.objects.filter(booking=booking, purpose="booking").exists())  # not Degaf's money

    # ------------------------------------------------------------------ safety
    def test_file_over_4mb_is_refused(self, _get):
        # Vercel refuses request bodies over 4.5 MB, so the limit is 4 MB with a clear message.
        bid = self.accepted()
        big = SimpleUploadedFile("shot.png", b"\x89PNG\r\n\x1a\n" + b"0" * (4 * 1024 * 1024), content_type="image/png")
        res = self.send(bid, self.degaf_cbe, file=big)
        self.assertEqual(res.status_code, 400)
        self.assertIn("4 MB", str(res.data))

    def test_only_real_screenshots_and_pdfs_are_stored(self, _get):
        bid = self.accepted()
        svg = SimpleUploadedFile("receipt.png", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script>'
                                                b"</svg>", content_type="image/png")
        res = self.send(bid, self.degaf_cbe, file=svg)
        self.assertEqual(res.status_code, 400)  # judged by its bytes, not by its name or content type
        png = SimpleUploadedFile("evil.html", b"\x89PNG\r\n\x1a\n" + b"0" * 64, content_type="text/html")
        res = self.send(bid, self.degaf_cbe, file=png)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertRegex(ManualPayment.objects.get(pk=res.data["id"]).receipt_file.name,
                         r"^payments/receipts/\d{4}/\d{2}/[0-9a-f]{24}\.png$")

    def test_no_double_payment(self, _get):
        bid = self.accepted()
        mp_id = self.send(bid, self.degaf_cbe, proof="FT24123ABCD9").data["id"]  # waits for a person (no key)
        res = self.client.post(f"/api/v1/payments/booking/{bid}/fee-checkout/", {}, format="json")
        self.assertEqual(res.status_code, 400)  # no Chapa payment while the transfer is checked
        self.assertIn("still being checked", str(res.data))
        # Paid another way meanwhile: the transfer is never applied a second time.
        booking = Booking.objects.get(pk=bid)
        other = Payment.objects.create(user=self.customer, purpose="booking_fee", booking=booking, status="success",
                                       amount=booking.commission_amount, paid_at=timezone.now())
        booking_services.fee_paid(booking, other)
        self.login(self.staff)
        res = self.client.post(f"/api/v1/manual-payments/{mp_id}/confirm/")
        self.assertEqual(res.status_code, 400)
        self.assertIn("already paid another way", str(res.data))
        self.assertEqual(ManualPayment.objects.get(pk=mp_id).status, "review")
        self.assertEqual(Payment.objects.filter(booking_id=bid, purpose="booking_fee", status="success").count(), 1)
        res = self.client.post(f"/api/v1/manual-payments/{mp_id}/reject/", {"reason": "Paid twice, sent it back"})
        self.assertEqual(res.data["status"], "rejected")

    def test_fee_paid_by_transfer_is_refunded_by_hand(self, _get):
        bid = self.accepted()
        mp_id = self.send(bid, self.degaf_cbe, proof="FT24123ABCD9").data["id"]
        self.login(self.staff)
        self.client.post(f"/api/v1/manual-payments/{mp_id}/confirm/")
        Booking.objects.filter(pk=bid).update(fee_status="refund_due")
        with override_settings(CHAPA={**settings.CHAPA, "SECRET_KEY": "CHASECK_TEST-x"}), \
                mock.patch("apps.payments.chapa.refund") as refund:
            booking_services.try_refund(Booking.objects.get(pk=bid))
        refund.assert_not_called()  # Chapa can't send back a bank transfer
        self.assertEqual(Booking.objects.get(pk=bid).fee_status, "refund_due")  # staff refund it (Refund due)

    @override_settings(**KEY)
    def test_checking_again_is_limited(self, _get):
        bid = self.accepted()
        bad = receipt(match=False, receiver="Someone Else", ref="CHQ0FJ4XXX")
        with mock.patch("apps.payments.receipts.requests.request", return_value=FakeRes(200, bad)):
            failed = self.send(bid, self.degaf_telebirr, proof="CHQ0FJ4XXX").data
        with mock.patch("apps.payments.receipts.requests.request", return_value=FakeRes(200, receipt())):
            newer = self.send(bid, self.degaf_telebirr, proof="CHQ0FJ403O").data
        self.assertEqual((failed["status"], newer["status"]), ("failed", "verified"))
        res = self.client.post(f"/api/v1/manual-payments/{failed['id']}/recheck/")
        self.assertEqual(res.status_code, 400)  # old proof can't come back once newer proof was sent
        with mock.patch("apps.payments.receipts.requests.request") as call:
            res = self.client.post(f"/api/v1/manual-payments/{newer['id']}/recheck/")
        call.assert_not_called()  # the bank already confirmed it: no second (paid) check
        self.assertEqual(res.data["status"], "verified")
        codes = [self.client.post(f"/api/v1/manual-payments/{newer['id']}/recheck/").status_code for _ in range(12)]
        self.assertEqual(codes[-1], 429)  # sending proof and checking again: 12 an hour

    # ------------------------------------------------------------------ two tries, then Chapa only
    @override_settings(**KEY)
    def test_two_tries_then_only_chapa(self, _get):
        bid = self.accepted()
        opts = self.options(bid)
        self.assertEqual((opts["tries_max"], opts["tries_used"], opts["tries_left"], opts["last_payment"]),
                         (2, 0, 2, None))
        wrong = receipt(match=False, receiver="Someone Else", ref="CHQ1111111")
        with mock.patch("apps.payments.receipts.requests.request", return_value=FakeRes(200, wrong)):
            first = self.send(bid, self.degaf_telebirr, proof="CHQ1111111").data
        self.assertEqual((first["status"], first["try_number"], first["tries_left"]), ("failed", 1, 1))
        with mock.patch("apps.payments.receipts.requests.request") as call:
            res = self.send(bid, self.degaf_telebirr, proof="chq1111111")  # the same wrong receipt again
        call.assert_not_called()
        self.assertEqual(res.status_code, 400)  # refused before the bank is asked: it doesn't use the last try
        opts = self.options(bid)
        self.assertEqual((opts["tries_used"], opts["tries_left"], opts["last_payment"]["id"]), (1, 1, first["id"]))

        wrong = receipt(when=timezone.now() - timedelta(days=20), ref="CHQ2222222")
        with mock.patch("apps.payments.receipts.requests.request", return_value=FakeRes(200, wrong)):
            second = self.send(bid, self.degaf_telebirr, proof="CHQ2222222").data
        self.assertEqual((second["status"], second["try_number"], second["tries_left"]), ("failed", 2, 0))
        with mock.patch("apps.payments.receipts.requests.request") as call:
            self.login(self.customer)
            res = self.client.post("/api/v1/manual-payments/", {"purpose": "booking_fee", "booking": bid,
                                                                "account": self.degaf_telebirr.id, "proof": "CHQ0FJ403O"},
                                   format="multipart", HTTP_ACCEPT_LANGUAGE="en")
        call.assert_not_called()
        self.assertEqual(res.status_code, 400)
        self.assertIn("Please pay with Chapa", res.data["detail"])
        opts = self.options(bid)
        self.assertEqual((opts["tries_used"], opts["tries_left"], opts["open_payment"]), (2, 0, None))
        self.assertEqual(ManualPayment.objects.filter(booking_id=bid).count(), 2)
        # The first try's card says no tries are left either.
        self.assertEqual(self.client.get(f"/api/v1/manual-payments/{first['id']}/").data["tries_left"], 0)

    @override_settings(**KEY)
    def test_unreadable_picture_is_refused(self, _get):
        bid = self.accepted()
        png = SimpleUploadedFile("cat.png", b"\x89PNG\r\n\x1a\n" + b"2" * 200, content_type="image/png")
        bad = FakeRes(502, {"error": {"code": "detection_failed", "message": "No receipt found in the image"}})
        with mock.patch("apps.payments.receipts.requests.request", return_value=bad):
            res = self.send(bid, self.degaf_telebirr, file=png)
        self.assertEqual((res.data["status"], res.data["checks"][0]["key"], res.data["tries_left"]), ("failed", "readable", 1))

    # ------------------------------------------------------------------ slow bank: "Pending", then the answer
    @override_settings(**KEY, LINKS_ET_WEBHOOK_SECRET="whsec_test")
    def test_slow_screenshot_is_pending_and_the_webhook_brings_the_answer(self, _get):
        bid = self.accepted()
        png = SimpleUploadedFile("shot.png", b"\x89PNG\r\n\x1a\n" + b"1" * 200, content_type="image/png")
        calls = []

        def slow(method, url, json=None, headers=None, **kw):
            calls.append((url, json, kw.get("timeout")))
            raise requests.ReadTimeout("no answer in time")

        with mock.patch("apps.payments.receipts.requests.request", side_effect=slow):
            res = self.send(bid, self.degaf_telebirr, file=png, secure=True)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual((res.data["status"], res.data["try_number"], res.data["tries_left"]), ("checking", 1, 1))
        mp = ManualPayment.objects.get(pk=res.data["id"])
        url, body, timeout = calls[0]
        self.assertEqual((url, timeout), ("https://links.test/api/verify-image", 25))
        hook = body["webhookUrl"]
        self.assertTrue(hook.startswith(f"https://testserver/api/v1/payments/links-et/webhook/?mp={mp.id}&token="))

        # links.et finishes later and sends the answer, signed, to the webhook.
        good = receipt()
        event = {"id": "evt_1", "type": "image.completed", "createdAt": "2026-12-15T10:00:00Z",
                 "data": {"upstream": {"result": good}, "receiverCheck": good["receiverCheck"],
                          "amountCheck": good["amountCheck"]}}
        raw = json.dumps(event).encode()
        path = hook.replace("https://testserver", "")
        self.assertEqual(self.hook(path, raw, secret="whsec_wrong").status_code, 401)
        self.assertEqual(self.hook(path.replace("token=", "token=0"), raw).status_code, 404)
        self.assertEqual(ManualPayment.objects.get(pk=mp.id).status, "checking")
        self.assertEqual(self.hook(path, raw).status_code, 200)
        self.assertEqual(ManualPayment.objects.get(pk=mp.id).status, "verified")
        title = localized(user_language(self.customer), "Receipt verified")  # they may have left the screen
        self.assertEqual(Notification.objects.filter(recipient=self.customer, title=title).count(), 1)
        self.assertEqual(self.hook(path, raw).status_code, 200)  # delivered twice: applied once
        self.assertEqual(Notification.objects.filter(recipient=self.customer, title=title).count(), 1)

    @override_settings(**KEY)
    def test_pending_answer_is_collected_with_the_same_key(self, _get):
        bid = self.accepted()
        png = SimpleUploadedFile("shot.png", b"\x89PNG\r\n\x1a\n" + b"3" * 200, content_type="image/png")
        good = receipt()
        answers = [requests.ReadTimeout("slow"),
                   FakeRes(200, {"upstream": {"result": good}, "receiverCheck": good["receiverCheck"],
                                 "amountCheck": good["amountCheck"]})]
        calls = []

        def fake(method, url, json=None, headers=None, **kw):
            calls.append((url, headers["Idempotency-Key"], json))
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch("apps.payments.receipts.requests.request", side_effect=fake):
            res = self.send(bid, self.degaf_telebirr, file=png)
            self.assertEqual(res.data["status"], "checking")
            mp = ManualPayment.objects.get(pk=res.data["id"])
            self.client.get(f"/api/v1/manual-payments/{mp.id}/")
            self.assertEqual(len(calls), 1)  # asked a moment ago: not again yet
            self.age(mp, seconds=40)
            res = self.client.get(f"/api/v1/manual-payments/{mp.id}/")
        self.assertEqual(res.data["status"], "verified")
        # The same call with the same key: links.et answers with the first call's result (no second check).
        self.assertEqual((calls[1][0], calls[1][1]), (calls[0][0], calls[0][1]))
        self.assertEqual(calls[1][2]["images"], calls[0][2]["images"])

    @override_settings(**KEY, LINKS_ET_WEBHOOK_SECRET="whsec_test")
    def test_no_answer_for_10_minutes_goes_to_a_person(self, _get):
        bid = self.accepted()
        png = SimpleUploadedFile("shot.png", b"\x89PNG\r\n\x1a\n" + b"4" * 200, content_type="image/png")
        with mock.patch("apps.payments.receipts.requests.request", side_effect=requests.ReadTimeout("slow")):
            res = self.send(bid, self.degaf_telebirr, file=png)
            mp = ManualPayment.objects.get(pk=res.data["id"])
            self.age(mp, seconds=11 * 60)
            res = self.client.get(f"/api/v1/manual-payments/{mp.id}/")
        self.assertEqual(res.data["status"], "review")
        title = localized(user_language(self.customer), "Receipt waiting for a check")
        self.assertTrue(Notification.objects.filter(recipient=self.customer, title=title).exists())
        # A late answer is still used while nobody has confirmed the payment.
        raw = json.dumps({"id": "evt_9", "type": "image.failed",
                          "data": {"error": {"code": "detection_failed", "message": "No receipt in the image"}}}).encode()
        path = manual.webhook_url(mp, "https://testserver").replace("https://testserver", "")
        self.assertEqual(self.hook(path, raw).status_code, 200)
        mp.refresh_from_db()
        self.assertEqual((mp.status, mp.checks[0]["key"]), ("failed", "readable"))

    def test_customers_cannot_add_accounts(self, _get):
        self.login(self.customer)
        res = self.client.post("/api/v1/payment-accounts/", {"provider": "cbe", "account_name": "Sara",
                                                             "account_number": "1000999988887"}, format="json")
        self.assertEqual(res.status_code, 403)

    def test_turned_off(self, _get):
        bid = self.accepted()
        self.commission(allow_manual_payments=False)
        res = self.send(bid, self.degaf_cbe, proof="FT24123ABCD9")
        self.assertEqual(res.status_code, 400)


class LinksEtSetupTests(PlatformTestCase):

    def test_answers_are_read_the_same_way_everywhere(self):
        queued = receipts.interpret(200, {"upstream": {"result": {"processingStatus": "queued", "requestId": "r-7"}}})
        self.assertEqual((queued["state"], queued["request_id"]), ("queued", "r-7"))  # read, bank still busy
        busy = receipts.interpret(200, {"processingStatus": "failed", "ok": False,
                                        "error": {"code": "upstream_timeout", "message": "Bank did not answer"}})
        self.assertEqual(busy["state"], "error")  # the bank's problem: a person checks, the try isn't wasted
        fake = receipts.interpret(200, {"processingStatus": "failed", "ok": False,
                                        "error": {"code": "receipt_not_found", "message": "No such receipt"}})
        self.assertEqual(fake["state"], "done")  # the customer's problem: evaluated as not genuine
        self.assertEqual(receipts.interpret(400, {})["state"], "done")
        self.assertEqual(receipts.interpret(502, {"error": {"code": "detection_failed"}})["code"], "detection_failed")

    def test_webhook_signature(self):
        body, now = b'{"id":"evt_1"}', 1_700_000_000
        sig = hmac.new(b"whsec_abc", b"1700000000." + body, hashlib.sha256).hexdigest()
        self.assertTrue(receipts.signature_ok(body, f"t={now},v1={sig}", "whsec_abc", now=now + 10))
        self.assertTrue(receipts.signature_ok(body, f"t={now},v1=00ff,v1={sig}", "whsec_abc", now=now))
        self.assertFalse(receipts.signature_ok(body, f"t={now},v1={sig}", "whsec_other", now=now))
        self.assertFalse(receipts.signature_ok(body + b" ", f"t={now},v1={sig}", "whsec_abc", now=now))
        self.assertFalse(receipts.signature_ok(body, f"t={now},v1={sig}", "whsec_abc", now=now + 301))  # too old
        self.assertFalse(receipts.signature_ok(body, "", "whsec_abc", now=now))

    def test_webhook_address_is_public_https_only(self):
        mp = ManualPayment(pk=5)
        self.assertTrue(manual.webhook_url(mp, "https://degaf.vercel.app/").startswith(
            "https://degaf.vercel.app/api/v1/payments/links-et/webhook/?mp=5&token="))
        for site in ("http://degaf.vercel.app", "https://localhost:8000", "https://192.168.1.4", "https://127.0.0.1", ""):
            self.assertEqual(manual.webhook_url(mp, site), "", site)
    """The key as pasted into Vercel, and the console's "Test links.et" button."""

    @override_settings(LINKS_ET_API_KEY=" vk_live_abc123\n")
    def test_key_with_space_or_line_break_still_works(self):
        self.assertEqual(receipts.LinksEt().key, "vk_live_abc123")
        self.assertTrue(receipts.configured())

    @override_settings(LINKS_ET_API_KEY="")
    def test_no_key(self):
        ok, message = receipts.check_connection()
        self.assertFalse(ok)
        self.assertIn("redeploy", message)

    @override_settings(LINKS_ET_API_KEY="vk_live_abc123", LINKS_ET_URL="https://links.test")
    def test_connection_answers(self):
        with mock.patch("apps.payments.receipts.requests.post", return_value=FakeRes(400, {"error": {"code": "bad_request"}})) as call:
            self.assertEqual(receipts.check_connection()[0], True)  # key accepted, the empty request refused
        self.assertEqual(call.call_args.kwargs["json"], {})  # no receipt sent: no bank asked, nothing counted
        self.assertEqual(call.call_args.kwargs["headers"]["x-api-key"], "vk_live_abc123")
        with mock.patch("apps.payments.receipts.requests.post", return_value=FakeRes(401, {"error": {"code": "invalid_key"}})):
            ok, message = receipts.check_connection()
        self.assertFalse(ok)
        self.assertIn("refused the key", message)
        with mock.patch("apps.payments.receipts.requests.post", side_effect=requests.ConnectionError()):
            ok, message = receipts.check_connection()
        self.assertFalse(ok)
        self.assertIn("can't reach links.et", message)

    @override_settings(LINKS_ET_API_KEY="vk_live_abc123", LINKS_ET_URL="https://links.test")
    def test_console_button(self):
        from django.test import Client

        staff = User.objects.create_user(phone="+251900000019", password="x", first_name="Admin",
                                         role=User.Role.ADMIN, is_staff=True)
        web = Client()
        web.force_login(staff)
        page = web.get("/console/manual-payments/")
        self.assertContains(page, "vk_live_abc123")
        self.assertContains(page, "Test links.et")
        with mock.patch("apps.payments.receipts.requests.post", return_value=FakeRes(400, {})):
            res = web.post("/console/manual-payments/test-links/", follow=True)
        self.assertContains(res, "links.et accepted the key")


class ExtractTests(PlatformTestCase):
    def test_finds_links_and_references(self):
        sms = ("You have transferred ETB 750.00 to Degaf. Receipt: "
               "https://transactioninfo.ethiotelecom.et/receipt/CHQ0FJ403O Thank you")
        self.assertEqual(receipts.extract(sms), ("https://transactioninfo.ethiotelecom.et/receipt/CHQ0FJ403O", ""))
        self.assertEqual(receipts.extract("Ref: FT24123ABCD9, amount 750", "cbe"), ("", "FT24123ABCD9"))
        self.assertEqual(receipts.extract("chq0fj403o"), ("", "CHQ0FJ403O"))
        self.assertEqual(receipts.provider_for_url("https://apps.cbe.com.et:100/?id=FT1"), "cbe")
        self.assertEqual(receipts.to_amount("1,400.50 Birr"), Decimal("1400.50"))
        self.assertIsNotNone(receipts.to_datetime("05-12-2026 14:30:00"))


def minimal_pdf(text):
    """A tiny one-page PDF with a line of text (enough for the PDF reader)."""
    stream = f"BT /F1 12 Tf 40 760 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out


@override_settings(DEBUG=True, CHAPA_TEST_MODE=True, MEDIA_ROOT=tempfile.mkdtemp())
@mock.patch("apps.core.routing.requests.get", side_effect=no_network)
class ManualPaymentConsoleTests(PlatformTestCase):
    """Degaf staff: add Degaf's accounts, review a receipt and confirm the money arrived."""

    setUp = ManualPaymentTests.setUp
    accepted = ManualPaymentTests.accepted
    send = ManualPaymentTests.send

    def test_console_queue_accounts_and_confirm(self, _get):
        from django.test import Client

        web = Client()
        web.force_login(self.staff)
        res = web.post("/console/payment-accounts/add/", {"provider": "awash", "account_name": "Degaf PLC",
                                                          "account_number": "0132 0045 6789", "sort_order": 3,
                                                          "is_active": "on"})
        self.assertEqual(res.status_code, 302)
        self.assertTrue(PaymentAccount.objects.filter(provider="awash", account_number="013200456789",
                                                      owner__isnull=True).exists())
        bid = self.accepted()
        mp_id = self.send(bid, self.degaf_cbe, proof="FT24123ABCD9").data["id"]  # no key: waits for a person
        page = web.get("/console/manual-payments/")
        self.assertContains(page, f"#{mp_id}")
        self.assertContains(page, "links.et")  # how to turn on the automatic check
        detail = web.get(f"/console/manual-payments/{mp_id}/")
        self.assertContains(detail, "FT24123ABCD9")
        self.assertContains(detail, "Money received")
        web.post(f"/console/manual-payments/{mp_id}/confirm/")
        self.assertEqual(ManualPayment.objects.get(pk=mp_id).status, "confirmed")
        self.assertEqual(Booking.objects.get(pk=bid).status, "accepted")
        self.assertContains(web.get(f"/console/bookings/{bid}/"), "Transfers with a receipt")

    def test_unknown_receipt_link_is_not_clickable(self, _get):
        from django.test import Client

        web = Client()
        web.force_login(self.staff)
        bid = self.accepted()
        mp_id = self.send(bid, self.degaf_cbe, proof="https://evil.example/receipt/123").data["id"]
        page = web.get(f"/console/manual-payments/{mp_id}/")
        self.assertContains(page, "evil.example/receipt/123")
        self.assertNotContains(page, 'href="https://evil.example')
