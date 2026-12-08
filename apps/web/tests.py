import tempfile

from django.test import Client, override_settings

from apps.accounts.models import User
from apps.bookings import services as booking_services
from apps.bookings.models import Booking
from apps.core.tests_utils import PlatformTestCase


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class ConsoleTests(PlatformTestCase):
    def setUp(self):
        self.staff = User.objects.create_user(phone="+251900000099", password="Admin@12345", first_name="Staff",
                                              role="admin", is_staff=True, is_superuser=True)
        self.web = Client()
        self.web.force_login(self.staff)
        self.free_requests()
        self.customer = self.make_customer()
        self.worker = self.make_worker()
        self.login(self.customer)
        bid = self.client.post("/api/v1/bookings/", self.booking_payload(self.worker), format="json").data["id"]
        b = Booking.objects.get(pk=bid)
        for step in (Booking.Status.ACCEPTED, Booking.Status.IN_PROGRESS):
            b = booking_services.transition(b, self.worker.user, step)
        self.booking = booking_services.transition(b, self.customer, Booking.Status.DISPUTED, note="Not finished")

    def test_resolve_dispute_for_professional(self):
        r = self.web.post(f"/console/bookings/{self.booking.pk}/resolve/complete/", {"note": "Photos confirm the job"})
        self.assertEqual(r.status_code, 302)
        self.booking.refresh_from_db()
        # The job is done, but the booking is completed only once the customer has paid
        self.assertEqual(self.booking.status, "payment_due")
        self.assertEqual(self.booking.worker_earning, self.booking.amount_due)  # no booking fee on free requests
        self.web.post(f"/console/bookings/{self.booking.pk}/pay/", {"method": "cash"})
        self.booking.refresh_from_db()
        self.assertEqual((self.booking.status, self.booking.payment_status), ("completed", "paid"))

    def test_dispute_reason_shown_to_staff(self):
        self.assertEqual(self.booking.dispute_reason, "other")
        self.assertEqual(self.booking.disputed_by, "customer")
        page = self.web.get(f"/console/bookings/{self.booking.pk}/")
        self.assertContains(page, "Not finished")
        self.assertContains(page, "Reported by the customer")

    def test_live_search_finds_people_by_words_and_phone(self):
        User.objects.create_user(phone="+251910001020", first_name="Mahlet", last_name="Yohannes", role="worker")
        User.objects.create_user(phone="+251976717113", first_name="Mahi", last_name="Nesru", email="mahi@gmail.com")
        for query, expected in (("mah", ["Mahi", "Mahlet"]), ("mahlet yoh", ["Mahlet"]), ("YOHANNES", ["Mahlet"]),
                                ("0976 717 113", ["Mahi"]), ("+251976717113", ["Mahi"]), ("0910001020", ["Mahlet"]),
                                ("mahi@gmail", ["Mahi"]), ("zzz", [])):
            page = self.web.get("/console/users/", {"q": query}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
            names = sorted(u.first_name for u in page.context["page_obj"])
            self.assertEqual(names, expected, query)
        self.assertContains(self.web.get("/console/users/", {"q": "mah"}), 'data-live-region="results"')

    def test_quick_search_groups(self):
        data = self.web.get("/console/search/", {"q": self.booking.reference}).json()
        self.assertEqual(data["groups"][0]["key"], "bookings")
        self.assertEqual(data["groups"][0]["items"][0]["url"], f"/console/bookings/{self.booking.pk}/")
        data = self.web.get("/console/search/", {"q": "sara"}).json()  # the customer
        self.assertIn("users", [g["key"] for g in data["groups"]])
        self.assertIn("bookings", [g["key"] for g in data["groups"]])  # her booking too
        self.assertEqual(self.web.get("/console/search/", {"q": ""}).json()["groups"], [])
        for url in ("/console/bookings/", "/console/workers/", "/console/agencies/", "/console/payments/"):
            self.assertEqual(self.web.get(url, {"q": "sara 0911"}).status_code, 200, url)

    def test_resolve_dispute_cancel_with_refund(self):
        Booking.objects.filter(pk=self.booking.pk).update(payment_status="paid")
        self.web.post(f"/console/bookings/{self.booking.pk}/resolve/cancel/", {"refund": "on"})
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, "cancelled")
        self.assertEqual(self.booking.payment_status, "refunded")

    def test_django_admin_hidden(self):
        self.assertRedirects(self.web.get("/admin/"), "/console/", fetch_redirect_response=False)

    def test_management_pages_load(self):
        for url in (f"/console/workers/{self.worker.pk}/edit/", "/console/payments/", "/console/settings/",
                    "/console/broadcast/", "/console/plans/new/", "/console/reviews/?rating=4"):
            self.assertEqual(self.web.get(url).status_code, 200, url)

    def test_non_staff_blocked(self):
        c = Client()
        c.force_login(self.customer)
        self.assertEqual(c.get(f"/console/workers/{self.worker.pk}/edit/").status_code, 302)


class ConsoleSecurityTests(PlatformTestCase):
    def test_every_console_page_requires_staff(self):
        from django.urls import get_resolver

        worker = self.make_worker()
        customer = self.make_customer()
        anon, client = Client(), Client()
        client.force_login(customer)
        prefix, resolver = get_resolver().namespace_dict["console"]
        checked = 0
        for pattern in resolver.url_patterns:
            name = pattern.name
            if name in ("login", "logout"):
                continue
            route = str(pattern.pattern).replace("<int:pk>", str(worker.pk)).replace("<str:tx_ref>", "X") \
                .replace("<slug:action>", "x").replace("<slug:outcome>", "x")
            url = "/" + prefix + route
            for c in (anon, client):
                r = c.get(url)
                self.assertIn(r.status_code, (302, 405), f"{url} is reachable without staff access")
            checked += 1
        self.assertGreater(checked, 30)

    def test_location_picker_saves(self):
        staff = User.objects.create_user(phone="+251900000098", password="Admin@12345", role="admin",
                                         is_staff=True, is_superuser=True)
        worker = self.make_worker(sub_city="Bole")
        c = Client()
        c.force_login(staff)
        page = c.get(f"/console/workers/{worker.pk}/edit/")
        form = page.context["profile"]
        from django.db.models.fields.files import FieldFile

        data = {f"w-{k}": v for k, v in form.initial.items()
                if v is not None and not isinstance(v, (list, dict, FieldFile))}
        data.update({"form": "profile", "u-first_name": "Dawit", "u-last_name": "", "u-phone": worker.user.phone, "u-email": "",
                     "w-latitude": "9.030000", "w-longitude": "38.750000", "w-location_source": "map",
                     "w-skills": "", "w-languages": "", "w-is_active": "on", "w-primary_category": worker.primary_category_id})
        r = c.post(f"/console/workers/{worker.pk}/edit/", data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", {}) and r.context["profile"].errors)
        worker.refresh_from_db()
        self.assertEqual((float(worker.latitude), worker.location_source), (9.03, "map"))
        self.assertIsNotNone(worker.location_updated_at)


class WorkerAvatarAndPinTests(PlatformTestCase):
    def setUp(self):
        from django.test import Client

        from apps.accounts.models import User

        self.staff = User.objects.create_user(phone="+251900000097", password="Admin@12345", first_name="Staff",
                                              role="admin", is_staff=True, is_superuser=True)
        self.web = Client()
        self.web.force_login(self.staff)
        self.worker = self.make_worker()

    def form(self, **extra):
        """POST data equal to what the edit page shows, plus `extra`."""
        from apps.web.forms_admin import WorkerAccountForm, WorkerProfileForm

        data = {"form": "profile"}
        for form in (WorkerAccountForm(instance=self.worker.user, prefix="u"),
                     WorkerProfileForm(instance=self.worker, prefix="w")):
            for name, field in form.fields.items():
                value = form[name].value()
                if value is None or name in ("avatar",) or hasattr(field.widget, "clear_checkbox_label"):
                    continue
                if isinstance(value, bool):
                    if value:
                        data[form.add_prefix(name)] = "on"
                    continue
                if isinstance(value, (list, tuple)) and name in ("skills", "languages"):
                    value = "\n".join(value)
                data[form.add_prefix(name)] = value
        data.update(extra)
        return data

    def test_staff_sets_new_pin(self):
        url = f"/console/workers/{self.worker.pk}/edit/"
        bad = self.web.post(url, self.form(**{"u-new_pin": "123456", "u-new_pin_confirm": "123456"}))
        self.assertContains(bad, "too easy to guess")
        res = self.web.post(url, self.form(**{"u-new_pin": "482915", "u-new_pin_confirm": "482915"}))
        self.assertEqual(res.status_code, 302, getattr(res, "context", None) and res.context.get("profile").errors)
        self.worker.user.refresh_from_db()
        self.assertTrue(self.worker.user.check_password("482915"))
        login = self.client.post("/api/v1/auth/pin/login/", {"phone": self.worker.user.phone, "pin": "482915"}, format="json")
        self.assertEqual(login.status_code, 200)

    def test_detail_page_shows_photo(self):
        from apps.accounts.models import User

        User.objects.filter(pk=self.worker.user.pk).update(avatar="degaf/avatars/pro.jpg")
        page = self.web.get(f"/console/workers/{self.worker.pk}/")
        self.assertContains(page, 'class="avatar avatar-lg"')
        self.assertContains(page, "pro.jpg")
