"""Shared helpers for API tests."""
from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.workers.models import ServiceCategory, WorkerProfile

PASSWORD = "Str0ng!Pass"


class PlatformTestCase(APITestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_platform", verbosity=0)
        cls.painter = ServiceCategory.objects.get(name="Painter")

    def _pre_setup(self):
        super()._pre_setup()
        cache.clear()  # commission settings, throttles and routes are cached

    def commission(self, **values):
        """Change the commission settings for this test (e.g. booking_fee_percent=0 for free requests)."""
        from apps.bookings.models import BookingSettings

        obj = BookingSettings.load()
        for key, value in values.items():
            setattr(obj, key, value)
        obj.save()
        return obj

    def free_requests(self):
        """Old flow: no booking fee, the professional accepts requests."""
        return self.commission(booking_fee_percent=Decimal("0"))

    def make_customer(self, phone="+251911000001"):
        return User.objects.create_user(phone=phone, password=PASSWORD, first_name="Sara", role=User.Role.CUSTOMER)

    def make_worker(self, phone="+251911000002", rate="300", **profile):
        user = User.objects.create_user(phone=phone, password=PASSWORD, first_name="Dawit", role=User.Role.WORKER)
        worker = WorkerProfile.objects.create(
            user=user, primary_category=self.painter, rate=Decimal(rate), headline="Painter", **profile
        )
        worker.categories.add(self.painter)
        return worker

    def login(self, user):
        self.client.force_authenticate(user)

    def booking_payload(self, worker, **extra):
        return {
            "worker": worker.id, "category": self.painter.id, "title": "Paint living room",
            "address": "Bole, Addis Ababa", "scheduled_date": str(timezone.localdate() + timedelta(days=2)),
            "estimated_units": "4", **extra,
        }
