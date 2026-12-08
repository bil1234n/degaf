"""Booking flow: free request → professional accepts (shares location) → customer pays the booking fee
→ booked → trip with live tracking → rest paid to the professional."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from apps.bookings import services
from apps.bookings.models import Booking
from apps.core.tests_utils import PlatformTestCase
from apps.payments.models import Payment

NO_CHAPA = {"SECRET_KEY": "", "PUBLIC_KEY": "", "WEBHOOK_SECRET": "", "BASE_URL": "https://api.chapa.co/v1",
            "TIMEOUT": 5}
JOB = {"latitude": 9.0102, "longitude": 38.7631}
PRO_HERE = {"latitude": 9.0300, "longitude": 38.7500, "accuracy": 12}


def no_network(*args, **kwargs):
    raise __import__("requests").ConnectionError("offline in tests")


@override_settings(DEBUG=True, CHAPA_TEST_MODE=True, CHAPA=NO_CHAPA)
@mock.patch("apps.core.routing.requests.get", side_effect=no_network)
class PaidBookingTests(PlatformTestCase):
    def setUp(self):
        self.commission(booking_fee_percent=Decimal("5"))
        self.customer = self.make_customer()
        self.worker = self.make_worker(rate="15000", price_unit="job")

    def book(self, **extra):
        self.login(self.customer)
        payload = self.booking_payload(self.worker, estimated_units="1", location_source="gps", **JOB)
        payload.update(extra)
        res = self.client.post("/api/v1/bookings/", payload, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        return res.data

    def accept(self, bid, location=PRO_HERE):
        self.login(self.worker.user)
        res = self.client.post(f"/api/v1/bookings/{bid}/accept/", location or {}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        return res.data

    def pay_fee(self, bid):
        self.login(self.customer)
        res = self.client.post(f"/api/v1/payments/booking/{bid}/fee-checkout/", {}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertIn("/payments/test-checkout/", res.data["checkout_url"])
        page = self.client.get(res.data["checkout_url"].replace("http://testserver", ""))
        self.assertContains(page, "TEST MODE")
        done = self.client.post(f"/payments/test-checkout/{res.data['tx_ref']}/", {"action": "pay"})
        self.assertEqual(done.status_code, 302)
        return res.data["tx_ref"]

    def booked(self, **extra):
        bid = self.book(**extra)["id"]
        self.accept(bid)
        self.pay_fee(bid)
        return bid

    def test_quote_shows_fee_and_rest(self, _get):
        res = self.client.get("/api/v1/bookings/quote/", {"worker": self.worker.id, "category": self.painter.id})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(Decimal(str(res.data["quoted_price"])), Decimal("15000.00"))
        self.assertEqual(Decimal(str(res.data["booking_fee"])), Decimal("750.00"))
        self.assertEqual(Decimal(str(res.data["balance"])), Decimal("14250.00"))
        self.assertTrue(res.data["pay_to_book"])
        self.assertTrue(res.data["fee_after_accept"])
        self.assertFalse(res.data["refund_on_worker_cancel"])  # the fee is not refundable by default

    def test_service_override_and_limits(self, _get):
        self.painter.booking_fee_percent = Decimal("10")
        self.painter.save()
        _percent, fee = services.fee_for(self.worker, self.painter, Decimal("15000"))
        self.assertEqual(fee, Decimal("1500.00"))
        self.commission(max_booking_fee=Decimal("1000"))
        self.assertEqual(services.fee_for(self.worker, self.painter, Decimal("15000"))[1], Decimal("1000"))
        self.commission(min_booking_fee=Decimal("50"), max_booking_fee=None)
        self.assertEqual(services.fee_for(self.worker, self.painter, Decimal("100"))[1], Decimal("50"))

    def test_request_accept_then_pay(self, _get):
        data = self.book()
        bid = data["id"]
        self.assertEqual((data["status"], data["fee_status"]), ("pending", "unpaid"))
        self.assertEqual(Decimal(data["commission_amount"]), Decimal("750.00"))
        self.assertIsNone(data["worker_phone"])
        # Nothing to pay before the professional says yes.
        res = self.client.post(f"/api/v1/payments/booking/{bid}/fee-checkout/", {}, format="json")
        self.assertEqual(res.status_code, 400)

        # The professional sees the exact place of the request (to decide and navigate), not the phone number.
        self.login(self.worker.user)
        self.assertEqual(self.client.get("/api/v1/bookings/").data["count"], 1)
        req = self.client.get(f"/api/v1/bookings/{bid}/").data
        self.assertTrue(req["location_exact"])
        self.assertEqual(req["address"], "Bole, Addis Ababa")
        self.assertAlmostEqual(req["latitude"], 9.0102)
        self.assertIsNone(req["customer_phone"])

        # Accepting shares where the professional is; the customer now pays to book.
        acc = self.accept(bid)
        self.assertEqual(acc["status"], "awaiting_payment")
        self.assertIsNotNone(acc["payment_due_at"])
        self.login(self.customer)
        track = self.client.get(f"/api/v1/bookings/{bid}/tracking/").data
        self.assertAlmostEqual(track["worker"]["latitude"], 9.03)
        self.assertGreater(track["distance_km"], 2)
        self.assertGreater(track["duration_min"], 0)
        self.login(self.worker.user)
        mine = self.client.get(f"/api/v1/bookings/{bid}/tracking/").data
        self.assertAlmostEqual(mine["destination"]["latitude"], 9.0102)

        self.pay_fee(bid)
        booking = Booking.objects.get(pk=bid)
        self.assertEqual((booking.status, booking.fee_status), ("accepted", "paid"))
        res = self.client.get(f"/api/v1/bookings/{bid}/")
        self.assertEqual(res.data["worker_phone"], self.worker.user.phone)
        self.login(self.worker.user)
        res = self.client.get(f"/api/v1/bookings/{bid}/")
        self.assertEqual(res.data["customer_phone"], self.customer.phone)
        self.assertTrue(res.data["location_exact"])
        self.assertAlmostEqual(res.data["latitude"], 9.0102)

    def test_trip_with_tracking_and_cash(self, _get):
        bid = self.booked()
        self.login(self.worker.user)
        self.assertEqual(self.client.post(f"/api/v1/bookings/{bid}/on-the-way/").data["status"], "on_the_way")
        ping = {"latitude": 9.0250, "longitude": 38.7540, "heading": 90, "speed": 8}
        self.assertEqual(self.client.post(f"/api/v1/bookings/{bid}/location/", ping, format="json").status_code, 200)
        self.login(self.customer)
        self.assertEqual(self.client.post(f"/api/v1/bookings/{bid}/location/", ping, format="json").status_code, 403)
        track = self.client.get(f"/api/v1/bookings/{bid}/tracking/").data
        self.assertTrue(track["tracking"])
        self.assertAlmostEqual(track["worker"]["latitude"], 9.025)
        self.assertGreater(track["distance_km"], 1)
        self.assertEqual(track["route"]["source"], "estimate")  # routing server unreachable → estimate
        self.assertEqual(len(track["trail"]), 1)
        # Polling again with the route version: same route, geometry left out.
        again = self.client.get(f"/api/v1/bookings/{bid}/tracking/", {"have": track["route_version"]}).data
        self.assertIsNone(again["route"])
        self.assertEqual(again["route_version"], track["route_version"])

        self.login(self.worker.user)
        for step, expected in (("arrived", "arrived"), ("start", "in_progress")):
            self.assertEqual(self.client.post(f"/api/v1/bookings/{bid}/{step}/").data["status"], expected)
        res = self.client.post(f"/api/v1/bookings/{bid}/complete/", format="json")
        self.assertEqual(res.data["status"], "payment_due")  # completed once the rest is paid
        self.assertEqual(Decimal(res.data["balance_due"]), Decimal("14250.00"))
        self.assertEqual(Decimal(res.data["worker_earning"]), Decimal("14250.00"))

        # Customer pays the rest in cash; the professional confirms.
        self.login(self.customer)
        res = self.client.post(f"/api/v1/bookings/{bid}/balance-method/", {"method": "cash"}, format="json")
        self.assertEqual(res.data["payment_method"], "cash")
        self.login(self.worker.user)
        res = self.client.post(f"/api/v1/bookings/{bid}/pay/", {"payment_method": "cash"}, format="json")
        self.assertEqual(res.data["payment_status"], "paid")
        self.assertEqual(res.data["status"], "completed")

    def test_route_follows_professional_and_updates_km_left(self, get):
        get.side_effect = None  # the routing server answers with a road through (9.02, 38.758)
        get.return_value = mock.Mock(json=mock.Mock(return_value={"code": "Ok", "routes": [{
            "distance": 3100, "duration": 600,
            "geometry": {"coordinates": [[38.75, 9.03], [38.758, 9.02], [38.7631, 9.0102]]}, "legs": []}]}))
        bid = self.booked()
        booking = services.transition(Booking.objects.get(pk=bid), self.worker.user, "on_the_way")
        first = services.tracking_payload(booking)
        self.assertEqual(first["route"]["source"], "osrm")
        services.record_location(booking, self.worker.user, 9.0200, 38.7580)
        second = services.tracking_payload(Booking.objects.get(pk=bid), have_version=first["route_version"])
        self.assertIsNone(second["route"])  # still on the same road: no new route
        self.assertLess(second["distance_km"], first["distance_km"])
        self.assertLessEqual(second["duration_min"], first["duration_min"])

    def test_customer_eta_follows_walking_or_driving(self, _get):
        bid = self.booked()
        self.login(self.worker.user)
        self.client.post(f"/api/v1/bookings/{bid}/on-the-way/")
        ping = {"latitude": 9.0250, "longitude": 38.7540, "mode": "car"}
        self.client.post(f"/api/v1/bookings/{bid}/location/", ping, format="json")
        self.login(self.customer)
        car = self.client.get(f"/api/v1/bookings/{bid}/tracking/").data
        self.login(self.worker.user)
        res = self.client.post(f"/api/v1/bookings/{bid}/location/", {**ping, "mode": "foot"}, format="json")
        self.assertEqual(res.data["trip_mode"], "foot")
        self.login(self.customer)
        foot = self.client.get(f"/api/v1/bookings/{bid}/tracking/").data
        self.assertEqual((car["trip_mode"], foot["trip_mode"]), ("car", "foot"))
        self.assertGreater(foot["duration_min"], car["duration_min"] * 3)

    def test_rest_paid_with_chapa_goes_to_professional(self, _get):
        bid = self.booked()
        booking = Booking.objects.get(pk=bid)
        for step in ("on_the_way", "in_progress", "completed"):
            booking = services.transition(booking, self.worker.user, step)
        self.login(self.customer)
        res = self.client.post(f"/api/v1/payments/booking/{bid}/checkout/", {}, format="json")
        self.assertEqual(Decimal(res.data["amount"]), Decimal("14250.00"))
        self.client.post(f"/payments/test-checkout/{res.data['tx_ref']}/", {"action": "pay"})
        booking.refresh_from_db()
        self.assertEqual(booking.payment_status, "paid")
        self.assertEqual(booking.status, "completed")  # paid online → completed
        self.assertEqual(booking.payout_status, "due")  # no payout account yet → Degaf pays out

    def test_booking_fee_is_not_refunded_by_default(self, _get):
        bid = self.booked()
        # A reason is required to cancel.
        res = self.client.post(f"/api/v1/bookings/{bid}/cancel/", format="json")
        self.assertEqual(res.status_code, 400)
        res = self.client.post(f"/api/v1/bookings/{bid}/cancel/", {"reason": "nope"}, format="json")
        self.assertEqual(res.status_code, 400)
        res = self.client.post(f"/api/v1/bookings/{bid}/cancel/", {"reason": "other"}, format="json")
        self.assertEqual(res.status_code, 400)  # "Something else" needs a few words
        res = self.client.post(f"/api/v1/bookings/{bid}/cancel/", {"reason": "found_other", "note": "cheaper"},
                               format="json")
        self.assertEqual((res.data["status"], res.data["fee_status"]), ("cancelled", "paid"))
        self.assertEqual(res.data["cancellation_reason"], "I found someone else: cheaper")
        # Once the customer has paid, the professional can no longer decline or cancel.
        other = self.booked()
        self.login(self.worker.user)
        for action in ("decline", "cancel"):
            res = self.client.post(f"/api/v1/bookings/{other}/{action}/", {"reason": "busy"}, format="json")
            self.assertEqual(res.status_code, 400)
            self.assertIn("Report a problem", str(res.data))
        self.assertEqual(Booking.objects.get(pk=other).status, "accepted")
        # …but can report a problem, and support decides.
        res = self.client.post(f"/api/v1/bookings/{other}/dispute/",
                               {"reason": "cant_come", "details": "My car broke down on the way"}, format="json")
        self.assertEqual(res.data["status"], "disputed")

    def test_refunds_when_turned_on(self, _get):
        self.commission(refund_on_customer_cancel=True, refund_on_worker_cancel=True)
        bid = self.booked()
        res = self.client.post(f"/api/v1/bookings/{bid}/cancel/", {"reason": "changed_mind"}, format="json")
        self.assertEqual(res.data["fee_status"], "refunded")  # test payments refund instantly
        # No refund once the professional is on the way, even when refunds are on.
        third = self.booked()
        services.transition(Booking.objects.get(pk=third), self.worker.user, "on_the_way")
        self.login(self.customer)
        res = self.client.post(f"/api/v1/bookings/{third}/cancel/", {"reason": "pro_late"}, format="json")
        self.assertEqual(res.data["fee_status"], "paid")

    def test_unpaid_accepted_requests_expire_and_late_payment_revives(self, _get):
        bid = self.book()["id"]
        self.accept(bid)
        self.login(self.customer)
        res = self.client.post(f"/api/v1/payments/booking/{bid}/fee-checkout/", {}, format="json")
        Payment.objects.filter(tx_ref=res.data["tx_ref"]).update(created_at=timezone.now() - timedelta(hours=1))
        Booking.objects.filter(pk=bid).update(accepted_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(services.expire_unpaid(force=True), 1)
        self.assertEqual(Booking.objects.get(pk=bid).status, "cancelled")
        self.client.post(f"/payments/test-checkout/{res.data['tx_ref']}/", {"action": "pay"})
        booking = Booking.objects.get(pk=bid)
        self.assertEqual((booking.status, booking.fee_status), ("accepted", "paid"))

    def test_now_request_without_address_and_expiry(self, _get):
        data = self.book(address="", is_asap=True, scheduled_date=None)
        self.assertTrue(data["is_asap"])
        self.assertEqual(data["scheduled_date"], str(timezone.localdate()))
        self.assertEqual(data["address"], "Pinned on the map · Kirkos, Addis Ababa")
        # Nothing to show where the job is → rejected.
        res = self.client.post("/api/v1/bookings/", self.booking_payload(self.worker, address=""), format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("address", res.data["error"]["fields"])
        # A "now" request nobody answers is closed after an hour.
        Booking.objects.filter(pk=data["id"]).update(created_at=timezone.now() - timedelta(hours=2))
        self.assertEqual(services.expire_unpaid(force=True), 1)
        booking = Booking.objects.get(pk=data["id"])
        self.assertEqual((booking.status, booking.cancelled_by), ("cancelled", "system"))

    def test_presence(self, _get):
        res = self.client.get(f"/api/v1/workers/{self.worker.id}/")
        self.assertEqual(res.data["presence"]["state"], "away")
        self.login(self.worker.user)
        self.client.post("/api/v1/workers/me/heartbeat/")
        self.assertEqual(self.client.get(f"/api/v1/workers/{self.worker.id}/").data["presence"]["state"], "online")
        bid = self.booked()
        services.transition(Booking.objects.get(pk=bid), self.worker.user, "on_the_way")
        self.assertEqual(self.client.get(f"/api/v1/workers/{self.worker.id}/").data["presence"]["state"], "busy")
        self.worker.is_available = False
        self.worker.save()
        self.assertEqual(self.client.get(f"/api/v1/workers/{self.worker.id}/").data["presence"]["state"], "offline")

    def test_payout_account_saved(self, _get):
        self.login(self.worker.user)
        res = self.client.put("/api/v1/workers/me/payout/", {"bank_name": "telebirr", "account_name": "Dawit",
                                                             "account_number": "0911 22 33 44"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["account_number"], "0911223344")
        self.assertFalse(res.data["split_ready"])  # needs Chapa keys to register the split


class RouteApiTests(PlatformTestCase):
    @mock.patch("apps.core.routing.requests.get")
    def test_osrm_route_parsed(self, get):
        get.return_value = mock.Mock(json=mock.Mock(return_value={"code": "Ok", "routes": [{
            "distance": 3200.4, "duration": 540.2, "geometry": {"coordinates": [[38.76, 9.01], [38.75, 9.03]]},
            "legs": [{"steps": [
                {"maneuver": {"type": "depart", "location": [38.76, 9.01]}, "name": "Bole Rd", "distance": 3000,
                 "duration": 500},
                {"maneuver": {"type": "arrive", "location": [38.75, 9.03]}, "name": "", "distance": 0, "duration": 0},
            ]}]}]}))
        res = self.client.get("/api/v1/route/", {"from": "9.01,38.76", "to": "9.03,38.75", "mode": "car"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["source"], "osrm")
        self.assertEqual(res.data["distance_m"], 3200)
        self.assertEqual(res.data["steps"][0]["name"], "Bole Rd")
        self.assertEqual(self.client.get("/api/v1/route/", {"from": "x", "to": "9,38"}).status_code, 400)
