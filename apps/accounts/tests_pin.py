from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.accounts.pin import normalize_phone


class PinAuthTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(phone="+251911223344", password="246810", first_name="Mahi")

    def test_normalize(self):
        for raw in ("0911223344", "911223344", "251911223344", "+251 911 22 33 44", "0711223344"):
            self.assertIsNotNone(normalize_phone(raw), raw)
        self.assertIsNone(normalize_phone("12345"))

    def test_check_phone(self):
        r = self.client.post("/api/v1/auth/phone/check/", {"phone": "0911223344"}, format="json")
        self.assertEqual(r.data, {"phone": "+251911223344", "exists": True, "first_name": "Mahi"})
        r = self.client.post("/api/v1/auth/phone/check/", {"phone": "0911000000"}, format="json")
        self.assertFalse(r.data["exists"])

    def test_pin_login_and_lockout(self):
        ok = self.client.post("/api/v1/auth/pin/login/", {"phone": "911223344", "pin": "246810"}, format="json")
        self.assertEqual(ok.status_code, 200)
        self.assertIn("access", ok.data["tokens"])
        for left in (4, 3, 2, 1):
            r = self.client.post("/api/v1/auth/pin/login/", {"phone": "911223344", "pin": "000001"}, format="json")
            self.assertEqual((r.data["code"], r.data["attempts_left"]), ("wrong_pin", left))
        r = self.client.post("/api/v1/auth/pin/login/", {"phone": "911223344", "pin": "000001"}, format="json")
        self.assertEqual((r.status_code, r.data["code"]), (423, "locked"))
        r = self.client.post("/api/v1/auth/pin/login/", {"phone": "911223344", "pin": "246810"}, format="json")
        self.assertEqual(r.data["code"], "locked")  # correct PIN still refused while locked

    def test_register_with_pin(self):
        r = self.client.post("/api/v1/auth/pin/register/", {"phone": "0922334455", "pin": "123456",
                                                             "first_name": "Abebe"}, format="json")
        self.assertEqual(r.data["code"], "pin_weak")
        r = self.client.post("/api/v1/auth/pin/register/", {"phone": "0922334455", "pin": "582914", "first_name": "Abebe",
                                                             "role": "worker", "language": "om"}, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        u = User.objects.get(phone="+251922334455")
        self.assertTrue(u.check_password("582914"))
        self.assertEqual(u.language, "om")
        self.assertTrue(hasattr(u, "worker_profile"))
        r = self.client.post("/api/v1/auth/pin/register/", {"phone": "+251922334455", "pin": "582914",
                                                             "first_name": "X"}, format="json")
        self.assertEqual(r.data["code"], "phone_taken")

    @override_settings(DEBUG=True)
    def test_forgot_and_reset(self):
        r = self.client.post("/api/v1/auth/pin/forgot/", {"phone": "0911223344"}, format="json")
        code = r.data["debug_code"]
        bad = self.client.post("/api/v1/auth/pin/reset/", {"phone": "0911223344", "code": "999999" if code != "999999" else "111110",
                                                           "pin": "582914"}, format="json")
        self.assertEqual(bad.data["code"], "code_invalid")
        ok = self.client.post("/api/v1/auth/pin/reset/", {"phone": "0911223344", "code": code, "pin": "582914"}, format="json")
        self.assertEqual(ok.status_code, 200, ok.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("582914"))
        again = self.client.post("/api/v1/auth/pin/reset/", {"phone": "0911223344", "code": code, "pin": "582915"}, format="json")
        self.assertEqual(again.data["code"], "code_expired")  # single use


class DeleteAccountTests(APITestCase):
    def test_delete_account_anonymizes(self):
        user = User.objects.create_user(phone="+251911000111", password="582914", first_name="Hana", email="h@x.et")
        self.client.force_authenticate(user)
        bad = self.client.post("/api/v1/auth/delete-account/", {"pin": "000001"}, format="json")
        self.assertEqual(bad.data["code"], "wrong_pin")
        ok = self.client.post("/api/v1/auth/delete-account/", {"pin": "582914"}, format="json")
        self.assertEqual(ok.status_code, 204)
        user.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertEqual((user.first_name, user.email), ("Deleted", None))
        self.assertFalse(User.objects.filter(phone="+251911000111").exists())  # number can register again
