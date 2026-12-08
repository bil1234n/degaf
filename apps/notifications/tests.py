from unittest import mock

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import User

from .models import Notification
from .services import notify


class NotificationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(phone="+251911000111", password="x", first_name="Abebe", role="worker")
        self.other = User.objects.create_user(phone="+251911000222", password="x", first_name="Sara")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_links_open_the_right_page(self):
        cases = [
            ("booking", {"booking_id": 7}, "/booking/7"),
            ("agency", {"invitation_id": 3}, "/invitations"),
            ("membership", {}, "/membership"),
            ("verification", {"credential_id": 2}, "/credentials"),
            ("verification", {}, "/profile"),
            ("system", {"broadcast": True}, ""),
        ]
        for kind, data, link in cases:
            n = notify(self.user, "t", "b", kind=kind, data=data)
            self.assertEqual(self.client.get(f"/api/v1/notifications/{n.id}/").data["link"], link, kind)

    def test_inbox_actions(self):
        a = notify(self.user, "One")
        notify(self.user, "Two")
        notify(self.other, "Not mine")
        res = self.client.get("/api/v1/notifications/unread-count/").data
        self.assertEqual(res["unread"], 2)
        self.client.post(f"/api/v1/notifications/{a.id}/read/")
        self.assertEqual(self.client.get("/api/v1/notifications/", {"is_read": "false"}).data["count"], 1)
        self.client.post(f"/api/v1/notifications/{a.id}/unread/")
        self.assertEqual(self.client.post("/api/v1/notifications/read-all/").data["updated"], 2)
        self.assertEqual(self.client.get("/api/v1/notifications/unread-count/").data["unread"], 0)
        self.assertEqual(self.client.delete(f"/api/v1/notifications/{a.id}/").status_code, 204)
        self.assertEqual(self.client.post("/api/v1/notifications/clear-read/").data["deleted"], 1)
        self.assertEqual(Notification.objects.filter(recipient=self.other).count(), 1)

    @override_settings(EXPO_PUSH_ENABLED=True)
    def test_push_carries_the_link_and_drops_dead_tokens(self):
        self.user.push_token = "ExponentPushToken[abc]"
        self.user.save()
        sent = {}

        class Res:
            def json(self):
                return {"data": {"status": "error", "details": {"error": "DeviceNotRegistered"}}}

        def fake_post(url, json, **kw):
            sent.update(json)
            return Res()

        with mock.patch("apps.notifications.services.requests.post", side_effect=fake_post), \
                mock.patch("apps.notifications.services.threading.Thread") as thread:
            thread.side_effect = lambda target, args, daemon: mock.Mock(start=lambda: target(*args))
            notify(self.user, "You're booked", "Go", kind="booking", data={"booking_id": 9})
        self.assertEqual(sent["data"]["link"], "/booking/9")
        self.assertEqual(sent["badge"], 1)
        self.user.refresh_from_db()
        self.assertEqual(self.user.push_token, "")
