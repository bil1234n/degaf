"""Create the reference data every installation needs: categories and plans.

Safe to run repeatedly (idempotent):  python manage.py setup_platform
"""
from decimal import Decimal

from django.core.management.base import BaseCommand

from apps.memberships.models import MembershipPlan
from apps.workers.models import ServiceCategory

CATEGORIES = [
    # name, amharic, icon (Ionicons), color, description
    ("Painter", "ቀለም ቀቢ", "color-palette-outline", "#E8590C", "Interior & exterior painting, finishing"),
    ("Mechanic", "መካኒክ", "construct-outline", "#1C7ED6", "Car, motorcycle and engine repair"),
    ("Motorcycle Delivery", "የሞተር ሳይክል አድራሽ", "bicycle-outline", "#F08C00", "Delivery, errands and courier rides"),
    ("Décor", "ዲኮር", "sparkles-outline", "#AE3EC9", "Event, wedding and home decoration"),
    ("Photographer", "ፎቶግራፈር", "camera-outline", "#0CA678", "Events, portraits, products"),
    ("Videographer", "ቪዲዮግራፈር", "videocam-outline", "#0B7285", "Event filming and editing"),
    ("Babysitter", "ሞግዚት", "happy-outline", "#F06595", "Child care at home, full or part time"),
    ("Electrician", "ኤሌክትሪሻን", "flash-outline", "#FAB005", "Wiring, installation and repairs"),
    ("Plumber", "የቧንቧ ሰራተኛ", "water-outline", "#228BE6", "Pipes, sanitary and water systems"),
    ("Carpenter", "አናጢ", "hammer-outline", "#A0522D", "Furniture, doors, wood works"),
    ("Cleaner", "ፅዳት", "sparkles", "#20C997", "Home, office and post-construction cleaning"),
    ("Tutor", "አስጠኚ", "school-outline", "#4C6EF5", "Private lessons for all grades"),
    ("Hair & Beauty", "የውበት ባለሙያ", "cut-outline", "#D6336C", "Hair, makeup and beauty services"),
    ("Driver", "ሹፌር", "car-outline", "#495057", "Private, family and event drivers"),
    ("Event Planner", "የዝግጅት አስተባባሪ", "calendar-outline", "#7048E8", "Weddings, parties and corporate events"),
    ("Satellite & TV Technician", "የዲሽ ቴክኒሻን", "tv-outline", "#15AABF", "Dish installation and TV repair"),
]

WORKER_PLANS = [
    dict(slug="worker-free", name="Starter", tier="free", tagline="Get discovered and start earning",
         price_monthly=0, price_yearly=0, commission_percent=15, max_active_bookings=3, max_categories=1,
         priority_boost=0, features=["Public professional profile", "Up to 3 active jobs", "1 service category",
                                     "Customer ratings & reviews"]),
    dict(slug="worker-silver", name="Silver", tier="silver", tagline="For growing professionals",
         price_monthly=299, price_yearly=2990, commission_percent=12, max_active_bookings=8, max_categories=3,
         priority_boost=5, features=["Everything in Starter", "Up to 8 active jobs", "3 service categories",
                                     "12% commission", "Search ranking boost"]),
    dict(slug="worker-gold", name="Gold", tier="gold", tagline="Stand out from the crowd",
         price_monthly=599, price_yearly=5990, commission_percent=9, max_active_bookings=20, max_categories=5,
         priority_boost=12, featured_listing=True, verified_badge=True, analytics=True,
         features=["Everything in Silver", "Featured on home screen", "Priority verification", "9% commission",
                   "Performance analytics"]),
    dict(slug="worker-platinum", name="Platinum", tier="platinum", tagline="Top professionals, top results",
         price_monthly=999, price_yearly=9990, commission_percent=6, max_active_bookings=0, max_categories=0,
         priority_boost=20, featured_listing=True, verified_badge=True, analytics=True,
         features=["Everything in Gold", "Unlimited jobs & categories", "6% commission", "Highest ranking boost",
                   "Dedicated support"]),
]

AGENCY_PLANS = [
    dict(slug="agency-free", name="Agency Starter", tier="free", tagline="List your agency and up to 5 workers",
         price_monthly=0, price_yearly=0, commission_percent=15, max_workers=5,
         features=["Agency profile page", "Up to 5 workers", "Booking dashboard"]),
    dict(slug="agency-gold", name="Agency Business", tier="gold", tagline="Grow your team on the platform",
         price_monthly=1999, price_yearly=19990, commission_percent=10, max_workers=50, priority_boost=10,
         featured_listing=True, verified_badge=True, analytics=True,
         features=["Up to 50 workers", "Featured agency listing", "10% commission", "Team analytics"]),
    dict(slug="agency-platinum", name="Enterprise", tier="platinum", tagline="For companies at scale",
         price_monthly=4999, price_yearly=49990, commission_percent=7, max_workers=0, priority_boost=18,
         featured_listing=True, verified_badge=True, analytics=True,
         features=["Unlimited workers", "7% commission", "Account manager", "Priority support"]),
]


# Afaan Oromo and Arabic names of the services above.
CATEGORY_NAMES = {
    "Painter": ("Dibaa Halluu", "دهّان"),
    "Mechanic": ("Makaanikii", "ميكانيكي"),
    "Motorcycle Delivery": ("Geejjiba Motoraa", "مندوب توصيل"),
    "Décor": ("Dekoorii", "ديكور"),
    "Photographer": ("Suuraa Kaasaa", "مصوّر فوتوغرافي"),
    "Videographer": ("Viidiyoo Kaasaa", "مصوّر فيديو"),
    "Babysitter": ("Guddiftuu", "جليسة أطفال"),
    "Electrician": ("Ogeessa Elektirikii", "كهربائي"),
    "Plumber": ("Ogeessa Ujummoo", "سبّاك"),
    "Carpenter": ("Hojjetaa Mukaa", "نجّار"),
    "Cleaner": ("Qulqulleessaa", "عامل نظافة"),
    "Tutor": ("Barsiisaa Dhuunfaa", "مدرّس خصوصي"),
    "Hair & Beauty": ("Rifeensaa fi Bareedina", "الشعر والتجميل"),
    "Driver": ("Konkolaachisaa", "سائق"),
    "Event Planner": ("Qindeessaa Ayyaanaa", "منظّم مناسبات"),
    "Satellite & TV Technician": ("Diishii fi TV", "فنّي الدش والتلفزيون"),
}


class Command(BaseCommand):
    help = "Create default service categories and membership plans."

    def handle(self, *args, **options):
        for order, (name, am, icon, color, desc) in enumerate(CATEGORIES):
            om, ar = CATEGORY_NAMES.get(name, ("", ""))
            ServiceCategory.objects.update_or_create(
                name=name,
                defaults=dict(name_am=am, name_om=om, name_ar=ar, icon=icon, color=color, description=desc,
                              sort_order=order),
            )
        for audience, plans in (("worker", WORKER_PLANS), ("agency", AGENCY_PLANS)):
            for order, plan in enumerate(plans):
                data = {k: (Decimal(str(v)) if k.startswith("price") or k == "commission_percent" else v)
                        for k, v in plan.items() if k != "slug"}
                MembershipPlan.objects.update_or_create(
                    slug=plan["slug"], defaults={**data, "audience": audience, "sort_order": order}
                )
        if options["verbosity"]:
            self.stdout.write(self.style.SUCCESS(
                f"✔ {ServiceCategory.objects.count()} categories, "
                f"{MembershipPlan.objects.count()} membership plans ready."
            ))
