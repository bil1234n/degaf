"""The app's languages on the server: API answers, notifications, labels and saved notes in English, Amharic,
Afaan Oromo and Arabic."""
import gettext as gettext_module
import sys
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.utils import translation

from apps.accounts.models import User
from apps.bookings.texts import shown
from apps.core.middleware import app_language
from apps.core.tests_utils import PlatformTestCase
from apps.memberships.models import MembershipPlan
from apps.memberships.serializers import MembershipPlanSerializer
from apps.notifications.models import Notification
from apps.notifications.services import localized, money, notify, user_language
from apps.workers.models import ServiceCategory
from apps.workers.serializers import ServiceCategorySerializer

LOCALE = Path(settings.BASE_DIR) / "locale"


class AppLanguageHeaderTests(SimpleTestCase):
    def test_first_language_the_app_asks_for(self):
        self.assertEqual(app_language("am"), "am")
        self.assertEqual(app_language("om-ET,en;q=0.5"), "om")
        self.assertEqual(app_language("ar"), "ar")
        self.assertEqual(app_language("en-US,en;q=0.9"), "en")
        self.assertEqual(app_language("AM"), "am")

    def test_other_languages_keep_djangos_choice(self):
        self.assertIsNone(app_language(""))
        self.assertIsNone(app_language(None))
        self.assertIsNone(app_language("fr-FR, am"))


class CatalogTests(SimpleTestCase):
    """The translation files are built from locale/*.py and keep every placeholder."""

    def setUp(self):
        sys.path.insert(0, str(LOCALE))
        import build_translations

        self.build = build_translations

    def tearDown(self):
        sys.path.remove(str(LOCALE))

    def test_placeholders_kept(self):
        _, result = self.build.catalogs()
        problems = []
        for lang, entries in result.items():
            problems += self.build.check_placeholders(entries, lang)
        self.assertEqual(problems, [])

    def test_compiled_files_are_up_to_date(self):
        """Run `python locale/build_translations.py` after changing a translation."""
        _, result = self.build.catalogs()
        for lang, entries in result.items():
            with open(LOCALE / lang / "LC_MESSAGES" / "django.mo", "rb") as fh:
                compiled = gettext_module.GNUTranslations(fh)
            stale = [k for k, v in entries.items() if compiled.gettext(k) != v]
            self.assertEqual(stale[:5], [], f"locale/{lang} is out of date")


class ApiLanguageTests(PlatformTestCase):
    def test_errors_come_back_in_the_apps_language(self):
        expected = {
            "en": "Authentication credentials were not provided.",
            "am": "እባክዎ መጀመሪያ ይግቡ።",
            "om": "Maaloo dursa seenaa.",
            "ar": "يرجى تسجيل الدخول أولاً.",
        }
        for lang, text in expected.items():
            response = self.client.get("/api/v1/bookings/", HTTP_ACCEPT_LANGUAGE=lang)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.data["detail"], text, lang)
            self.assertEqual(response["Content-Language"], lang)

    def test_own_messages_are_translated(self):
        worker = self.make_worker()
        self.login(worker.user)
        payload = self.booking_payload(worker)
        response = self.client.post("/api/v1/bookings/", payload, format="json", HTTP_ACCEPT_LANGUAGE="om")
        self.assertEqual(response.status_code, 403, response.data)
        self.assertEqual(response.data["detail"], "Ogeeyyii qabachuu kan danda’an herrega maamilaa qofa.")


class NotificationLanguageTests(TestCase):
    def make(self, phone, language):
        return User.objects.create_user(phone=phone, password="x", first_name="Abebe", language=language)

    def test_each_reader_gets_their_language(self):
        texts = {}
        for phone, lang in (("+251911100001", "en"), ("+251911100002", "am"), ("+251911100003", "om"),
                            ("+251911100004", "ar")):
            user = self.make(phone, lang)
            notify(user, "Booking fee refunded", "%(amount)s for %(ref)s is on its way back to you.",
                   params={"amount": money(Decimal("1250.00")), "ref": "DGF-1001"})
            n = Notification.objects.get(recipient=user)
            texts[lang] = (n.title, n.body)
        self.assertEqual(texts["en"], ("Booking fee refunded", "1,250 ETB for DGF-1001 is on its way back to you."))
        self.assertEqual(texts["am"], ("የማስያዣ ክፍያው ተመልሷል", "ለDGF-1001 የከፈሉት 1,250 ብር ወደ እርስዎ እየተመለሰ ነው።"))
        self.assertEqual(texts["om"][0], "Kaffaltiin qabachiisaa deebi’eera")
        self.assertIn("1,250 Birrii", texts["om"][1])
        self.assertEqual(texts["ar"][0], "تم استرداد رسوم الحجز")
        self.assertIn("1,250 بر", texts["ar"][1])

    def test_unknown_language_falls_back_to_english(self):
        user = self.make("+251911100005", "am")
        user.language = "xx"
        self.assertEqual(user_language(user), "en")
        self.assertEqual(localized("en", "Payment received"), "Payment received")

    def test_typed_text_is_sent_as_written(self):
        user = self.make("+251911100006", "om")
        notify(user, "Verification not approved", "%(reason)s", params={"reason": "Photo is 50% blurry"})
        n = Notification.objects.get(recipient=user)
        self.assertEqual(n.title, "Mirkaneessi hin fudhatamne")
        self.assertEqual(n.body, "Photo is 50% blurry")


class LabelTests(TestCase):
    def test_service_names_and_descriptions(self):
        category = ServiceCategory.objects.create(name="Plumber", name_am="የቧንቧ ሠራተኛ", name_om="Ogeessa Ujummoo",
                                                  name_ar="سبّاك", description="Pipes, sanitary and water systems")
        with translation.override("ar"):
            data = ServiceCategorySerializer(category).data
        self.assertEqual(data["name_ar"], "سبّاك")
        self.assertEqual(data["name_om"], "Ogeessa Ujummoo")
        self.assertEqual(data["description"], "الأنابيب والأدوات الصحية وأنظمة المياه")

    def test_plans_are_translated_and_staff_text_kept(self):
        plan = MembershipPlan.objects.create(slug="t-gold", name="Gold", tier="gold", tagline="Stand out from the crowd",
                                             features=["Priority verification", "Free coffee on Fridays"])
        with translation.override("om"):
            data = MembershipPlanSerializer(plan).data
        self.assertEqual(data["name"], "Warqee")
        self.assertEqual(data["tagline"], "Kanneen biroo irraa adda baa’aa mul’adhaa")
        self.assertEqual(data["features"], ["Mirkaneessa dursa qabu", "Free coffee on Fridays"])
        with translation.override("am"):
            self.assertEqual(MembershipPlanSerializer(plan).data["name"], "ጎልድ")

    def test_saved_notes_are_shown_in_the_readers_language(self):
        with translation.override("am"):
            self.assertEqual(shown("Booking fee paid (75.00 ETB) – booked"), "የማስያዣ ክፍያ ተከፍሏል (75 ብር) – ተይዟል")
            self.assertEqual(shown("Request sent"), "ጥያቄው ተልኳል")
            self.assertEqual(shown("I found someone else: cheaper nearby"), "ሌላ ሰው አግኝቻለሁ: cheaper nearby")
            self.assertEqual(shown("my own words"), "my own words")
        with translation.override("ar"):
            self.assertEqual(shown("300.00 ETB received (Cash)"), "تم استلام 300 بر (نقدًا)")
        with translation.override("en"):
            self.assertEqual(shown("Request sent"), "Request sent")
