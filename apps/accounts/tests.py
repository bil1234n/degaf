from rest_framework import status

from apps.accounts.models import User
from apps.core.tests_utils import PASSWORD, PlatformTestCase


class AuthTests(PlatformTestCase):
    def test_register_customer_returns_tokens(self):
        res = self.client.post("/api/v1/auth/register/", {
            "phone": "+251922000001", "password": PASSWORD, "first_name": "Sara", "role": "customer",
        })
        self.assertEqual(res.status_code, status.HTTP_201_CREATED, res.data)
        self.assertIn("access", res.data["tokens"])
        self.assertEqual(res.data["user"]["role"], "customer")

    def test_register_worker_creates_profile(self):
        res = self.client.post("/api/v1/auth/register/", {
            "phone": "+251922000002", "password": PASSWORD, "first_name": "Dawit", "role": "worker",
            "headline": "Painter",
        })
        self.assertEqual(res.status_code, 201, res.data)
        self.assertIsNotNone(res.data["user"]["worker_profile_id"])

    def test_register_agency_requires_name(self):
        res = self.client.post("/api/v1/auth/register/", {
            "phone": "+251922000003", "password": PASSWORD, "first_name": "Abebe", "role": "agency",
        })
        self.assertEqual(res.status_code, 400)
        self.assertIn("agency_name", res.data["error"]["fields"])

    def test_login_with_phone_or_email(self):
        User.objects.create_user(phone="+251922000004", email="a@b.com", password=PASSWORD, first_name="A")
        for identifier in ("+251922000004", "a@b.com"):
            res = self.client.post("/api/v1/auth/login/", {"identifier": identifier, "password": PASSWORD})
            self.assertEqual(res.status_code, 200, res.data)
        res = self.client.post("/api/v1/auth/login/", {"identifier": "a@b.com", "password": "wrong"})
        self.assertEqual(res.status_code, 400)

    def test_me_requires_auth(self):
        self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 401)
        self.login(self.make_customer())
        self.assertEqual(self.client.get("/api/v1/auth/me/").data["first_name"], "Sara")
