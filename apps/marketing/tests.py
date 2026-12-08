from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from apps.core.tests_utils import PlatformTestCase
from apps.marketing.models import Banner
from apps.workers.models import WorkerProfile


class DiscoveryTests(PlatformTestCase):
    def setUp(self):
        self.near = self.make_worker()
        self.far = self.make_worker(phone="+251911000003")
        WorkerProfile.objects.filter(pk=self.near.pk).update(latitude=Decimal("9.0100"), longitude=Decimal("38.7600"),
                                                              qualification_level="bachelors", rate=500)
        WorkerProfile.objects.filter(pk=self.far.pk).update(latitude=Decimal("9.1500"), longitude=Decimal("38.9000"),
                                                             qualification_level="skilled", rate=2000)

    def test_distance_ordering_and_radius(self):
        res = self.client.get("/api/v1/workers/?lat=9.01&lng=38.76&ordering=distance_km")
        ids = [w["id"] for w in res.data["results"]]
        self.assertEqual(ids[:2], [self.near.pk, self.far.pk])
        self.assertLess(res.data["results"][0]["distance_km"], 1)
        res = self.client.get("/api/v1/workers/?lat=9.01&lng=38.76&radius_km=5")
        self.assertEqual([w["id"] for w in res.data["results"]], [self.near.pk])

    def test_map_endpoint_and_education_filter(self):
        res = self.client.get("/api/v1/workers/map/?lat=9.01&lng=38.76")
        self.assertEqual(res.data[0]["id"], self.near.pk)
        self.assertEqual(res.data[0]["latitude"], 9.01)  # approximate (3 decimals) for privacy
        res = self.client.get("/api/v1/workers/?qualification=bachelors,masters")
        self.assertEqual([w["id"] for w in res.data["results"]], [self.near.pk])
        res = self.client.get("/api/v1/workers/?max_rate=1000")
        self.assertEqual([w["id"] for w in res.data["results"]], [self.near.pk])

    def test_category_starting_price(self):
        slug = self.near.primary_category.slug
        cat = next(c for c in self.client.get("/api/v1/categories/").data if c["slug"] == slug)
        self.assertEqual(Decimal(cat["starting_price"]), Decimal("500"))

    def test_banners_by_audience_and_schedule(self):
        Banner.objects.create(title="All", audience="all")
        Banner.objects.create(title="Pros", audience="worker")
        Banner.objects.create(title="Expired", ends_at=timezone.now() - timedelta(days=1))
        Banner.objects.create(title="Later", starts_at=timezone.now() + timedelta(days=1))
        guest = [b["title"] for b in self.client.get("/api/v1/banners/").data]
        self.assertEqual(guest, ["All"])
        self.login(self.near.user)
        pro = sorted(b["title"] for b in self.client.get("/api/v1/banners/").data)
        self.assertEqual(pro, ["All", "Pros"])
        b = Banner.objects.get(title="All")
        self.client.post(f"/api/v1/banners/{b.pk}/click/")
        b.refresh_from_db()
        self.assertEqual((b.views, b.clicks), (2, 1))


class AppUpdateTests(PlatformTestCase):
    def setUp(self):
        from django.test import Client

        from apps.accounts.models import User

        self.staff = User.objects.create_user(phone="+251900000098", password="Admin@12345", first_name="Staff",
                                              role="admin", is_staff=True, is_superuser=True)
        self.web = Client()
        self.web.force_login(self.staff)

    def test_no_popup_until_set(self):
        res = self.client.get("/api/v1/app/version/", {"platform": "android", "version": "1.0.0"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["update"], "none")

    def test_console_sets_force_and_optional_popups(self):
        page = self.web.get("/console/settings/")
        self.assertContains(page, "App updates")
        bad = self.web.post("/console/settings/", {"android_version": "", "android_update": "force", "android_url": "",
                                                    "ios_update": "none"})
        self.assertEqual(bad.status_code, 200)  # needs a version and a store link
        self.assertContains(bad, "Enter the version that is in the store.")
        ok = self.web.post("/console/settings/", {
            "android_version": "1.3.0", "android_update": "force",
            "android_url": "https://play.google.com/store/apps/details?id=com.degaf.app",
            "ios_version": "1.2.0", "ios_update": "optional", "ios_url": "https://apps.apple.com/app/id1234567890",
            "message": "Live tracking is faster", "message_am": ""})
        self.assertEqual(ok.status_code, 302)
        old = self.client.get("/api/v1/app/version/", {"platform": "android", "version": "1.2.9"}).data
        self.assertEqual((old["update"], old["latest_version"]), ("force", "1.3.0"))
        self.assertEqual(old["message"], "Live tracking is faster")
        same = self.client.get("/api/v1/app/version/", {"platform": "android", "version": "1.3.0"}).data
        self.assertEqual(same["update"], "none")
        ios = self.client.get("/api/v1/app/version/", {"platform": "ios", "version": "1.1.5"}).data
        self.assertEqual((ios["update"], ios["store_url"]), ("optional", "https://apps.apple.com/app/id1234567890"))
        newer = self.client.get("/api/v1/app/version/", {"platform": "ios", "version": "1.10.0"}).data
        self.assertEqual(newer["update"], "none")  # 1.10.0 is newer than 1.2.0
