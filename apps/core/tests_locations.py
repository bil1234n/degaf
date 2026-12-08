from apps.agencies.models import Agency
from apps.core.tests_utils import PlatformTestCase
from apps.workers.models import WorkerProfile


class LocationTests(PlatformTestCase):
    def setUp(self):
        self.worker = self.make_worker(sub_city="Bole")
        self.owner = self.make_customer(phone="+251911000009")
        self.owner.role = "agency"
        self.owner.save()
        self.agency = Agency.objects.create(owner=self.owner, name="Kirkos Pros", sub_city="Kirkos")

    def test_defaults_put_everyone_on_the_map(self):
        self.worker.refresh_from_db()
        self.assertEqual(self.worker.location_source, "area")
        self.assertAlmostEqual(float(self.worker.latitude), 8.995, delta=0.01)  # Bole centre, spread a little
        self.assertEqual(self.agency.location_source, "area")
        self.assertAlmostEqual(float(self.agency.latitude), 9.008, delta=0.01)  # Kirkos

    def test_worker_sets_gps_and_agency_location(self):
        self.login(self.worker.user)
        r = self.client.post("/api/v1/workers/me/location/", {"source": "gps", "latitude": 9.03, "longitude": 38.75}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data["location_source"], "gps")
        r = self.client.post("/api/v1/workers/me/location/", {"source": "agency"}, format="json")
        self.assertEqual(r.status_code, 400)  # not in an agency yet
        WorkerProfile.objects.filter(pk=self.worker.pk).update(agency=self.agency, employment_type="agency")
        r = self.client.post("/api/v1/workers/me/location/", {"source": "agency"}, format="json")
        self.assertEqual(r.data.get("location_source"), "agency", r.data)
        # the agency moves -> its team members who use the agency location move too
        self.login(self.owner)
        self.client.post("/api/v1/agencies/mine/location/", {"source": "map", "latitude": 9.05, "longitude": 38.80}, format="json")
        self.worker.refresh_from_db()
        self.assertAlmostEqual(float(self.worker.latitude), 9.05, places=4)

    def test_nearby_returns_workers_and_agencies(self):
        r = self.client.get("/api/v1/nearby/?lat=9.0&lng=38.77&radius_km=10")
        self.assertEqual([w["id"] for w in r.data["workers"]], [self.worker.pk])
        self.assertEqual([a["id"] for a in r.data["agencies"]], [self.agency.pk])
        r = self.client.get("/api/v1/nearby/?lat=9.0&lng=38.77&radius_km=10&kind=agencies")
        self.assertEqual(r.data["workers"], [])
        r = self.client.get("/api/v1/nearby/?lat=12.6&lng=37.45&radius_km=10")  # Gondar: nobody
        self.assertEqual((r.data["workers"], r.data["agencies"]), ([], []))

    def test_invalid_point_rejected(self):
        self.login(self.worker.user)
        r = self.client.post("/api/v1/workers/me/location/", {"source": "map"}, format="json")
        self.assertEqual(r.status_code, 400)


class CoordinateTypeTests(PlatformTestCase):
    """Apps do maths on coordinates, so every endpoint must send numbers, never strings."""

    def test_agency_and_worker_endpoints_send_numbers(self):
        owner = self.make_customer(phone="+251911777001")
        owner.role = "agency"
        owner.save()
        agency = Agency.objects.create(owner=owner, name="Num Test", sub_city="Bole")
        worker = self.make_worker(phone="+251911777002", sub_city="Yeka")
        for path in (f"/api/v1/agencies/{agency.pk}/", f"/api/v1/workers/{worker.pk}/"):
            data = self.client.get(path).json()
            self.assertIsInstance(data["latitude"], float, path)
            self.assertIsInstance(data["longitude"], float, path)
        self.login(owner)
        mine = self.client.get("/api/v1/agencies/mine/").json()
        self.assertIsInstance(mine["latitude"], float)


class CloudinaryNameTests(PlatformTestCase):
    """Uploads from Windows: backslashes must become '/', odd formats become JPG."""

    def test_windows_path_and_avif(self):
        from unittest import mock

        from django.core.files.base import ContentFile

        from apps.core.storage import CloudinaryMediaStorage

        storage = CloudinaryMediaStorage(folder="degaf")
        fake = {"resource_type": "image", "version": 1, "public_id": "x", "format": "jpg"}
        with mock.patch("cloudinary.uploader.upload", return_value=fake) as upload:
            storage._save("avatars\\2026\\12\\hacker_56613392.avif", ContentFile(b"img"))
        kwargs = upload.call_args.kwargs
        self.assertTrue(kwargs["public_id"].startswith("degaf/avatars/2026/12/hacker_56613392_"))
        self.assertNotIn("\\", kwargs["public_id"])
        self.assertEqual(kwargs["resource_type"], "image")
        self.assertEqual(kwargs["format"], "jpg")
