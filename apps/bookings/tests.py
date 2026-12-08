from decimal import Decimal

from apps.bookings.models import Booking
from apps.core.tests_utils import PlatformTestCase
from apps.memberships.models import MembershipPlan, Subscription


class BookingFlowTests(PlatformTestCase):
    """Free request flow (booking fee set to 0 %)."""

    def setUp(self):
        self.free_requests()
        self.customer = self.make_customer()
        self.worker = self.make_worker()

    def create_booking(self):
        self.login(self.customer)
        res = self.client.post("/api/v1/bookings/", self.booking_payload(self.worker), format="json")
        self.assertEqual(res.status_code, 201, res.data)
        return res.data

    def test_full_lifecycle_updates_stats_and_commission(self):
        data = self.create_booking()
        self.assertEqual(Decimal(data["quoted_price"]), Decimal("1200.00"))  # 300 x 4h
        self.assertIsNone(data["worker_phone"])  # hidden until accepted
        bid = data["id"]

        self.login(self.worker.user)
        for step in ("accept", "start"):
            self.assertEqual(self.client.post(f"/api/v1/bookings/{bid}/{step}/").status_code, 200)
        res = self.client.post(f"/api/v1/bookings/{bid}/complete/", {"final_price": "1500"}, format="json")
        # Job done, but not completed until the customer has paid
        self.assertEqual(res.data["status"], "payment_due")
        self.assertIsNotNone(res.data["work_done_at"])
        self.assertIsNone(res.data["completed_at"])
        # No booking fee → the professional keeps the whole price
        self.assertEqual(Decimal(res.data["commission_amount"]), Decimal("0.00"))
        self.assertEqual(Decimal(res.data["worker_earning"]), Decimal("1500.00"))
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.completed_jobs, 0)

        self.login(self.customer)  # customers can't mark their own cash as paid
        res = self.client.post("/api/v1/bookings/%s/pay/" % bid, {"payment_method": "cash"}, format="json")
        self.assertEqual(res.status_code, 403)
        self.login(self.worker.user)
        res = self.client.post("/api/v1/bookings/%s/pay/" % bid, {"payment_method": "cash"}, format="json")
        self.assertEqual(res.data["payment_status"], "paid")
        self.assertEqual(res.data["status"], "completed")  # fully paid → completed
        self.assertIsNotNone(res.data["completed_at"])

        self.login(self.customer)
        res = self.client.post("/api/v1/reviews/", {"booking": bid, "rating": 5, "comment": "Great"}, format="json")
        self.assertEqual(res.status_code, 201, res.data)

        self.worker.refresh_from_db()
        self.assertEqual(self.worker.completed_jobs, 1)
        self.assertEqual(self.worker.success_rate, Decimal("100.00"))
        self.assertEqual(self.worker.average_rating, Decimal("5.00"))
        self.assertGreater(self.worker.rank_score, 0)

    def test_customer_cannot_accept_and_invalid_transitions_rejected(self):
        bid = self.create_booking()["id"]
        self.assertEqual(self.client.post(f"/api/v1/bookings/{bid}/accept/").status_code, 403)
        self.login(self.worker.user)
        self.assertEqual(self.client.post(f"/api/v1/bookings/{bid}/complete/").status_code, 400)

    def test_review_only_after_completion_and_once(self):
        bid = self.create_booking()["id"]
        res = self.client.post("/api/v1/reviews/", {"booking": bid, "rating": 4}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_worker_cancel_after_accept_lowers_success_rate(self):
        bid = self.create_booking()["id"]
        self.login(self.worker.user)
        self.client.post(f"/api/v1/bookings/{bid}/accept/")
        self.client.post(f"/api/v1/bookings/{bid}/cancel/", {"note": "Sick"}, format="json")
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.cancelled_jobs, 1)
        self.assertEqual(self.worker.success_rate, Decimal("0"))

    def test_active_job_limit_from_membership(self):
        self.login(self.worker.user)
        ids = []
        for _ in range(4):
            self.login(self.customer)
            ids.append(self.client.post("/api/v1/bookings/", self.booking_payload(self.worker), format="json").data["id"])
        self.login(self.worker.user)
        for bid in ids[:3]:
            self.assertEqual(self.client.post(f"/api/v1/bookings/{bid}/accept/").status_code, 200)
        res = self.client.post(f"/api/v1/bookings/{ids[3]}/accept/")
        self.assertEqual(res.status_code, 400)  # free plan: 3 active jobs

    def test_gold_membership_rate_when_plan_rates_are_on(self):
        self.commission(booking_fee_percent=Decimal("5"), use_plan_rates=True)
        plan = MembershipPlan.objects.get(slug="worker-gold")
        Subscription.objects.create(user=self.worker.user, plan=plan, amount=plan.price_monthly).activate()
        data = self.create_booking()
        self.assertEqual(data["status"], "pending")  # a request first; the fee is paid after acceptance
        self.assertEqual(Decimal(data["commission_percent"]), Decimal("9.00"))
        self.assertEqual(Decimal(data["commission_amount"]), Decimal("108.00"))  # 9 % of 1200
        self.worker.refresh_from_db()
        self.assertTrue(self.worker.is_featured)

    def test_users_only_see_their_bookings(self):
        self.create_booking()
        self.login(self.make_customer(phone="+251911999999"))
        self.assertEqual(self.client.get("/api/v1/bookings/").data["count"], 0)
        self.assertEqual(Booking.objects.count(), 1)


class PaymentDueAndProblemTests(PlatformTestCase):
    """The booking is completed only when fully paid; "Report a problem" needs a reason; one-star reviews."""

    def setUp(self):
        self.free_requests()
        self.customer = self.make_customer()
        self.worker = self.make_worker()
        self.login(self.customer)
        self.bid = self.client.post("/api/v1/bookings/", self.booking_payload(self.worker), format="json").data["id"]
        self.login(self.worker.user)
        for step in ("accept", "start", "complete"):
            self.assertEqual(self.client.post(f"/api/v1/bookings/{self.bid}/{step}/").status_code, 200)

    def test_job_done_waits_for_payment_and_is_active(self):
        self.login(self.customer)
        data = self.client.get(f"/api/v1/bookings/{self.bid}/").data
        self.assertEqual(data["status"], "payment_due")
        self.assertEqual(Decimal(data["balance_due"]), Decimal("1200.00"))
        self.assertTrue(data["customer_phone"])  # contact stays open while paying
        active = self.client.get("/api/v1/bookings/", {"as": "customer", "scope": "active"}).data
        self.assertEqual([b["id"] for b in active["results"]], [self.bid])

    def test_review_is_one_star_rating_after_the_job(self):
        self.login(self.customer)
        res = self.client.post("/api/v1/reviews/", {"booking": self.bid, "rating": 5}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertTrue(res.data["would_recommend"])  # follows from the stars
        self.assertIsNone(res.data["quality"])
        res = self.client.post("/api/v1/reviews/", {"booking": self.bid, "rating": 2}, format="json")
        self.assertEqual(res.status_code, 400)  # once per booking

    def test_low_rating_means_not_recommended(self):
        self.login(self.customer)
        res = self.client.post("/api/v1/reviews/", {"booking": self.bid, "rating": 2, "comment": "Late"},
                               format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertFalse(res.data["would_recommend"])

    def test_report_a_problem_needs_a_reason_and_details(self):
        self.login(self.customer)
        url = f"/api/v1/bookings/{self.bid}/dispute/"
        self.assertEqual(self.client.post(url, {}, format="json").status_code, 400)
        res = self.client.post(url, {"reason": "poor_quality"}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("details", res.data["error"]["fields"])
        res = self.client.post(url, {"reason": "nonsense", "details": "The wall is still wet."}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("reason", res.data["error"]["fields"])
        res = self.client.post(url, {"reason": "poor_quality", "details": "  Paint   is peeling   off  "},
                               format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["status"], "disputed")
        self.assertEqual(res.data["dispute_reason"], "poor_quality")
        self.assertEqual(res.data["dispute_details"], "Paint is peeling off")
        self.assertEqual(res.data["disputed_by"], "customer")
        self.assertIn("Poor quality work", res.data["events"][-1]["note"])

    def test_professional_reports_unpaid_job_without_losing_success_rate(self):
        self.login(self.worker.user)
        res = self.client.post(f"/api/v1/bookings/{self.bid}/dispute/",
                               {"reason": "not_paid", "details": "Customer left without paying."}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["disputed_by"], "worker")
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.success_rate, Decimal("0"))  # no completed jobs yet, and no failure counted
        b = Booking.objects.get(pk=self.bid)
        self.assertEqual((b.status, b.disputed_by), ("disputed", "worker"))

    def test_nothing_left_to_pay_completes_at_once(self):
        Booking.objects.filter(pk=self.bid).update(status="in_progress", payment_status="paid", work_done_at=None)
        self.login(self.worker.user)
        res = self.client.post(f"/api/v1/bookings/{self.bid}/complete/")
        self.assertEqual(res.data["status"], "completed")
