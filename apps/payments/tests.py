import hashlib
import hmac
import json
from decimal import Decimal
from unittest import mock

from django.test import override_settings

from apps.bookings import services as booking_services
from apps.bookings.models import Booking
from apps.core.tests_utils import PlatformTestCase
from apps.memberships.models import MembershipPlan, Subscription
from apps.payments.models import Payment

CHAPA = {"SECRET_KEY": "CHASECK_TEST-abc", "PUBLIC_KEY": "", "WEBHOOK_SECRET": "hook-secret",
         "BASE_URL": "https://api.chapa.co/v1", "TIMEOUT": 5}


def fake_response(payload, code=200):
    r = mock.Mock()
    r.status_code = code
    r.json.return_value = payload
    return r


@override_settings(CHAPA=CHAPA, SITE_URL="https://api.degaf.test")
class ChapaPaymentTests(PlatformTestCase):
    def setUp(self):
        self.free_requests()
        self.customer = self.make_customer()
        self.worker = self.make_worker()
        self.login(self.customer)
        bid = self.client.post("/api/v1/bookings/", self.booking_payload(self.worker), format="json").data["id"]
        booking = Booking.objects.get(pk=bid)
        for step in (Booking.Status.ACCEPTED, Booking.Status.IN_PROGRESS, Booking.Status.COMPLETED):
            booking = booking_services.transition(booking, self.worker.user, step)
        self.booking = booking

    @mock.patch("apps.payments.chapa.requests.post")
    def test_checkout_returns_chapa_url(self, post):
        post.return_value = fake_response({"status": "success", "data": {"checkout_url": "https://checkout.chapa.co/x"}})
        res = self.client.post(f"/api/v1/payments/booking/{self.booking.id}/checkout/", {}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["checkout_url"], "https://checkout.chapa.co/x")
        sent = post.call_args.kwargs["json"]
        self.assertEqual(sent["amount"], "1200.00")
        self.assertEqual(sent["currency"], "ETB")
        # Return/callback addresses use the address the app reached (works with ngrok); SITE_URL otherwise.
        self.assertTrue(sent["callback_url"].endswith("/api/v1/payments/chapa/webhook/"))
        self.assertTrue(sent["callback_url"].startswith("http://testserver"))
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer CHASECK_TEST-abc")

    @mock.patch("apps.payments.chapa.requests.get")
    @mock.patch("apps.payments.chapa.requests.post")
    def test_verify_marks_booking_paid(self, post, get):
        post.return_value = fake_response({"status": "success", "data": {"checkout_url": "https://c/x"}})
        tx = self.client.post(f"/api/v1/payments/booking/{self.booking.id}/checkout/", {}, format="json").data["tx_ref"]
        get.return_value = fake_response({"status": "success", "data": {
            "status": "success", "amount": "1200.00", "method": "telebirr", "reference": "APabc", "charge": "42"}})
        res = self.client.post(f"/api/v1/payments/{tx}/verify/")
        self.assertEqual(res.data["status"], "success")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.payment_status, "paid")
        self.assertEqual(self.booking.status, "completed")
        self.assertEqual(self.booking.payment_method, "chapa")
        self.assertEqual(Payment.objects.get(tx_ref=tx).charge, Decimal("42"))

    @mock.patch("apps.payments.chapa.requests.get")
    @mock.patch("apps.payments.chapa.requests.post")
    def test_underpaid_amount_is_rejected(self, post, get):
        post.return_value = fake_response({"status": "success", "data": {"checkout_url": "https://c/x"}})
        tx = self.client.post(f"/api/v1/payments/booking/{self.booking.id}/checkout/", {}, format="json").data["tx_ref"]
        get.return_value = fake_response({"status": "success", "data": {"status": "success", "amount": "10"}})
        res = self.client.post(f"/api/v1/payments/{tx}/verify/")
        self.assertEqual(res.data["status"], "failed")
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.payment_status, "unpaid")
        self.assertEqual(self.booking.status, "payment_due")  # not completed while unpaid

    @mock.patch("apps.payments.chapa.requests.get")
    @mock.patch("apps.payments.chapa.requests.post")
    def test_webhook_requires_valid_signature(self, post, get):
        post.return_value = fake_response({"status": "success", "data": {"checkout_url": "https://c/x"}})
        tx = self.client.post(f"/api/v1/payments/booking/{self.booking.id}/checkout/", {}, format="json").data["tx_ref"]
        body = json.dumps({"tx_ref": tx, "status": "success"}).encode()
        bad = self.client.post("/api/v1/payments/chapa/webhook/", body, content_type="application/json",
                               HTTP_X_CHAPA_SIGNATURE="nope")
        self.assertEqual(bad.status_code, 401)
        get.return_value = fake_response({"status": "success", "data": {"status": "success", "amount": "1200"}})
        sig = hmac.new(b"hook-secret", body, hashlib.sha256).hexdigest()
        ok = self.client.post("/api/v1/payments/chapa/webhook/", body, content_type="application/json",
                              HTTP_X_CHAPA_SIGNATURE=sig)
        self.assertEqual(ok.status_code, 200)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.payment_status, "paid")

    def test_customer_cannot_self_confirm_payment(self):
        for method in ("telebirr", "cash"):
            res = self.client.post(f"/api/v1/bookings/{self.booking.id}/pay/", {"payment_method": method},
                                   format="json")
            self.assertEqual(res.status_code, 403)
        self.login(self.worker.user)
        res = self.client.post(f"/api/v1/bookings/{self.booking.id}/pay/", {"payment_method": "telebirr"},
                               format="json")
        self.assertEqual(res.status_code, 400)  # online payments are confirmed by Chapa
        res = self.client.post(f"/api/v1/bookings/{self.booking.id}/pay/", {"payment_method": "cash"}, format="json")
        self.assertEqual(res.data["payment_status"], "paid")

    @mock.patch("apps.payments.chapa.requests.get")
    @mock.patch("apps.payments.chapa.requests.post")
    def test_membership_activates_after_payment(self, post, get):
        plan = MembershipPlan.objects.get(slug="worker-gold")
        self.login(self.worker.user)
        sub = self.client.post("/api/v1/subscriptions/subscribe/", {"plan": plan.id}, format="json").data
        self.assertEqual(sub["status"], "pending_payment")
        post.return_value = fake_response({"status": "success", "data": {"checkout_url": "https://c/x"}})
        tx = self.client.post(f"/api/v1/payments/subscription/{sub['id']}/checkout/", {}, format="json").data["tx_ref"]
        get.return_value = fake_response({"status": "success", "data": {"status": "success", "amount": "599"}})
        self.client.post(f"/api/v1/payments/{tx}/verify/")
        self.assertEqual(Subscription.objects.get(pk=sub["id"]).status, "active")

    @mock.patch("apps.payments.chapa.requests.get")
    def test_return_page_renders(self, get):
        p = Payment.objects.create(user=self.customer, purpose="booking", booking=self.booking, amount=Decimal("1200"))
        get.return_value = fake_response({"status": "success", "data": {"status": "success", "amount": "1200"}})
        res = self.client.get(f"/payments/return/{p.tx_ref}/?app=1")
        self.assertContains(res, "degaf://payment")
        self.assertEqual(Payment.objects.get(pk=p.pk).status, "success")


class NotConfiguredTests(PlatformTestCase):
    @override_settings(CHAPA={**CHAPA, "SECRET_KEY": ""})
    def test_clear_error_without_keys(self):
        self.free_requests()
        customer = self.make_customer()
        worker = self.make_worker()
        self.login(customer)
        bid = self.client.post("/api/v1/bookings/", self.booking_payload(worker), format="json").data["id"]
        b = Booking.objects.get(pk=bid)
        for step in (Booking.Status.ACCEPTED, Booking.Status.IN_PROGRESS, Booking.Status.COMPLETED):
            b = booking_services.transition(b, worker.user, step)
        res = self.client.post(f"/api/v1/payments/booking/{bid}/checkout/", {}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("CHAPA_SECRET_KEY", res.data["detail"])
