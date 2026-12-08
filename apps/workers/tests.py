from apps.core.tests_utils import PlatformTestCase
from apps.workers.models import WorkerProfile


class WorkerSearchTests(PlatformTestCase):
    def test_public_list_filters(self):
        self.make_worker(phone="+251911000010", qualification_level="bachelors",
                         verification_status=WorkerProfile.Verification.VERIFIED)
        self.make_worker(phone="+251911000011")
        res = self.client.get("/api/v1/workers/?category=painter")
        self.assertEqual(res.data["count"], 2)
        self.assertEqual(self.client.get("/api/v1/workers/?verified=true").data["count"], 1)
        self.assertEqual(self.client.get("/api/v1/workers/?has_education=false").data["count"], 1)

    def test_categories_include_counts(self):
        self.make_worker()
        res = self.client.get("/api/v1/categories/")
        painter = next(c for c in res.data if c["slug"] == "painter")
        self.assertEqual(painter["worker_count"], 1)

    def test_worker_updates_own_profile_category_limit(self):
        worker = self.make_worker()
        self.login(worker.user)
        from apps.workers.models import ServiceCategory

        ids = list(ServiceCategory.objects.values_list("id", flat=True)[:2])
        res = self.client.patch("/api/v1/workers/me/", {"categories": ids}, format="json")
        self.assertEqual(res.status_code, 400)  # free plan: 1 category
        res = self.client.patch("/api/v1/workers/me/", {"headline": "Senior painter"}, format="json")
        self.assertEqual(res.data["headline"], "Senior painter")

    def test_credential_upload_sets_pending(self):
        worker = self.make_worker()
        self.login(worker.user)
        res = self.client.post("/api/v1/my/credentials/", {
            "credential_type": "certificate", "title": "COC Level III", "institution": "TVET",
        })
        self.assertEqual(res.status_code, 201, res.data)
        worker.refresh_from_db()
        self.assertEqual(worker.verification_status, "pending")


class AgencyTests(PlatformTestCase):
    def test_invite_and_accept(self):
        from apps.accounts.models import User
        from apps.agencies.models import Agency

        owner = User.objects.create_user(phone="+251933000001", password="x", first_name="Abebe", role="agency")
        agency = Agency.objects.create(owner=owner, name="Addis Pro", agency_type="company")
        worker = self.make_worker()

        self.login(owner)
        res = self.client.post("/api/v1/agencies/mine/invite/", {"worker": worker.id}, format="json")
        self.assertEqual(res.status_code, 201, res.data)

        self.login(worker.user)
        res = self.client.post(f"/api/v1/agency-invitations/{res.data['id']}/accept/")
        self.assertEqual(res.status_code, 200, res.data)
        worker.refresh_from_db()
        self.assertEqual(worker.agency, agency)
        self.assertEqual(worker.employment_type, "company")
