"""Fill the database with realistic demo data for development and demos.

    python manage.py seed_demo            # adds demo data
    python manage.py seed_demo --reset    # removes previous demo users first

Every demo mobile account signs in with the PIN  246810
"""
import random
import time
from datetime import timedelta
from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import OperationalError, connections, transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.agencies.models import Agency, VerificationStatus
from apps.bookings import services as booking_services
from apps.bookings.models import Booking, TrackPoint
from apps.memberships.models import MembershipPlan, Subscription
from apps.payments.models import Payment
from apps.reviews.models import Review
from apps.workers.models import Credential, ServiceCategory, WorkerProfile
from apps.workers.services import refresh_worker_stats

PASSWORD = "246810"  # 6-digit PIN for the mobile app
DEMO_PREFIX = "+25191000"  # all demo phones start with this

AGENCIES = [
    ("Addis Pro Services PLC", "company", "Licensed maintenance company for homes and offices across Addis Ababa.",
     "Abebe", "Kebede"),
    ("Selam Décor & Events", "agency", "Weddings, birthdays and corporate events decorated with Habesha elegance.",
     "Selam", "Tesfaye"),
    ("Habesha Care Agency", "agency", "Trusted, background-checked babysitters and nannies.", "Meron", "Alemu"),
]

# first, last, category, qualification, years, rate, unit, agency index or None, headline, credentials
WORKERS = [
    ("Dawit", "Mekonnen", "Painter", "tvet", 8, 350, "hour", 0, "Interior & exterior painter, clean finishing",
     [("certificate", "COC Level III – Building Painting", "Entoto Polytechnic College", 2017)]),
    ("Yonas", "Girma", "Mechanic", "diploma", 11, 500, "hour", 0, "Toyota & Suzuki specialist mechanic",
     [("diploma", "Diploma in Automotive Technology", "Tegbare-id Polytechnic", 2013)]),
    ("Bereket", "Haile", "Motorcycle Delivery", "skilled", 4, 150, "job", None, "Fast & careful city deliveries",
     [("license", "Motorcycle Driving License", "Addis Ababa Transport Authority", 2021)]),
    ("Hana", "Tadesse", "Décor", "bachelors", 6, 4500, "job", 1, "Wedding & event decoration designer",
     [("degree", "BA in Interior Design", "Addis Ababa University", 2018)]),
    ("Samuel", "Bekele", "Photographer", "bachelors", 9, 6000, "job", None, "Wedding and portrait photographer",
     [("degree", "BA in Journalism & Communication", "Addis Ababa University", 2015),
      ("training", "Advanced Wedding Photography", "Nikon School Online", 2019)]),
    ("Tigist", "Worku", "Babysitter", "training", 5, 600, "day", 2, "Caring nanny, first-aid trained",
     [("training", "Pediatric First Aid & CPR", "Ethiopian Red Cross Society", 2022)]),
    ("Mulugeta", "Assefa", "Electrician", "tvet", 12, 400, "hour", 0, "Licensed electrician – homes & offices",
     [("certificate", "COC Level IV – Electrical Installation", "General Wingate Polytechnic", 2012)]),
    ("Kalkidan", "Fikre", "Babysitter", "skilled", 3, 500, "day", 2, "Patient & playful babysitter", []),
    ("Ermias", "Desta", "Carpenter", "skilled", 15, 450, "hour", None, "Custom furniture & kitchen cabinets", []),
    ("Liya", "Mesfin", "Hair & Beauty", "tvet", 7, 1200, "job", None, "Bridal makeup & hair styling",
     [("certificate", "Beauty & Cosmetology Certificate", "Lion Beauty Academy", 2018)]),
    ("Abel", "Teshome", "Tutor", "masters", 6, 400, "hour", None, "Math & physics tutor (Grades 9–12)",
     [("degree", "MSc in Applied Mathematics", "Addis Ababa University", 2020)]),
    ("Natnael", "Wolde", "Plumber", "skilled", 9, 350, "hour", 0, "Leak repair & bathroom installation", []),
    ("Ruth", "Getachew", "Cleaner", "skilled", 4, 800, "day", None, "Deep cleaning for homes and offices", []),
    ("Henok", "Alemayehu", "Videographer", "diploma", 5, 8000, "job", None, "Cinematic wedding films",
     [("diploma", "Diploma in Film Production", "Blue Nile Film Academy", 2019)]),
    ("Selamawit", "Abate", "Décor", "skilled", 3, 3000, "job", 1, "Birthday & baby shower decor", []),
    ("Biruk", "Tilahun", "Motorcycle Delivery", "skilled", 2, 120, "job", None, "Same-day parcel delivery", []),
    ("Getnet", "Ayele", "Mechanic", "skilled", 18, 400, "hour", None, "Motorcycle & bajaj repair expert", []),
    ("Mahlet", "Yohannes", "Event Planner", "bachelors", 8, 15000, "job", 1, "Full-service wedding planner",
     [("degree", "BA in Management", "St. Mary's University", 2016)]),
]

CUSTOMERS = [("Sara", "Hailu"), ("Michael", "Tsegaye"), ("Bethlehem", "Kassa"), ("Robel", "Negash"),
             ("Feven", "Gebre")]

SUB_CITIES = ["Bole", "Yeka", "Kirkos", "Arada", "Lideta", "Kolfe Keranio", "Nifas Silk-Lafto", "Gullele",
              "Akaky Kaliti", "Addis Ketema", "Lemi Kura"]

# Approximate centre of each sub-city, used to place professionals on the NearBy map.
SUB_CITY_CENTRES = {
    "Bole": (8.9950, 38.7880), "Yeka": (9.0450, 38.8050), "Kirkos": (9.0080, 38.7550), "Arada": (9.0340, 38.7520),
    "Lideta": (9.0120, 38.7350), "Kolfe Keranio": (9.0150, 38.6950), "Nifas Silk-Lafto": (8.9600, 38.7300),
    "Gullele": (9.0600, 38.7350), "Akaky Kaliti": (8.8900, 38.7800), "Addis Ketema": (9.0330, 38.7350),
    "Lemi Kura": (9.0100, 38.8600),
}

BANNERS = [
    dict(title="Trusted pros, one tap away", title_am="የታመኑ ባለሙያዎች፣ በአንድ ንክኪ",
         title_om="Ogeeyyii amanamoo, tuqaa tokkoon", title_ar="محترفون موثوقون بلمسة واحدة",
         subtitle="Every verified professional has checked ID and certificates.",
         subtitle_am="እያንዳንዱ የተረጋገጠ ባለሙያ መታወቂያውና የምስክር ወረቀቱ ተፈትሿል።",
         subtitle_om="Ogeessa mirkanaa’e hundaaf ID fi ragaan ilaalameera.",
         subtitle_ar="تم التحقق من هوية وشهادات كل محترف موثّق.",
         cta_label="Find a pro", cta_label_am="ባለሙያ ያግኙ", cta_label_om="Ogeessa argadhu", cta_label_ar="اعثر على محترف",
         icon="shield-checkmark", theme="navy", link_type="search", link_value="", sort_order=1),
    dict(title="Fresh paint for the holidays", title_am="ለበዓል አዲስ ቀለም",
         title_om="Halluu haaraa ayyaanaaf", title_ar="طلاء جديد للأعياد",
         subtitle="Top-rated painters across Addis Ababa, starting from 400 ETB.",
         subtitle_am="በአዲስ አበባ ከፍተኛ ደረጃ ያላቸው ቀለም ቀቢዎች፣ ከ400 ብር ጀምሮ።",
         subtitle_om="Dibdoota halluu filatamoo Finfinnee keessaa, Birrii 400 irraa.",
         subtitle_ar="أفضل الدهّانين تقييمًا في أديس أبابا، ابتداءً من 400 بر.",
         cta_label="See painters", cta_label_am="ቀለም ቀቢዎችን ይመልከቱ", cta_label_om="Dibdoota halluu ilaali",
         cta_label_ar="عرض الدهّانين", icon="color-palette", theme="gold", link_type="category", link_value="painter",
         sort_order=2),
    dict(title="Grow your business on Degaf", title_am="ሥራዎን በደጋፍ ያሳድጉ",
         title_om="Daldala kee Degaf irratti guddisi", title_ar="نمِّ عملك على Degaf",
         subtitle="Gold members get lower commission and more visibility.",
         subtitle_am="የወርቅ አባላት ዝቅተኛ ኮሚሽን እና የበለጠ ታይነት ያገኛሉ።",
         subtitle_om="Miseensonni Warqee komishinii xiqqaa fi mul’ata dabalataa argatu.",
         subtitle_ar="يحصل أعضاء العضوية الذهبية على عمولة أقل وظهور أكبر.",
         cta_label="View plans", cta_label_am="ጥቅሎችን ይመልከቱ", cta_label_om="Karoorota ilaali", cta_label_ar="عرض الخطط",
         icon="rocket", theme="purple", link_type="membership", link_value="", audience="worker", sort_order=3),
]

COMMENTS = [
    "Excellent work, very professional and on time.",
    "Great quality. Would definitely book again!",
    "Friendly, clean and finished earlier than expected.",
    "Good job overall, communication could be a bit better.",
    "Highly recommended. Fair price and great attitude.",
    "Very skilled and respectful. Thank you!",
]


class Command(BaseCommand):
    help = "Seed realistic demo data (agencies, workers, customers, bookings, reviews)."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete existing demo data first")

    def step(self, label, fn, attempts=3):
        """Run one part of the seed in its own transaction.

        If the database drops the connection, reconnect and retry that part
        only, instead of losing everything that was already saved.
        """
        for attempt in range(1, attempts + 1):
            try:
                with transaction.atomic():
                    return fn()
            except OperationalError as exc:
                connections.close_all()
                if attempt == attempts:
                    raise
                self.stdout.write(self.style.WARNING(
                    f"  database connection lost during {label} ({str(exc).splitlines()[0]}), retrying…"))
                time.sleep(2 * attempt)

    def handle(self, *args, **options):
        random.seed(42)
        call_command("setup_platform", verbosity=0)

        if options["reset"]:
            def reset():
                demo = User.objects.filter(phone__startswith=DEMO_PREFIX)
                Review.objects.filter(reviewer__in=demo).delete()
                Payment.objects.filter(user__in=demo).delete()
                Booking.objects.filter(customer__in=demo).delete()
                Booking.objects.filter(worker__user__in=demo).delete()
                Subscription.objects.filter(user__in=demo).delete()
                demo.delete()
            self.step("reset", reset)
            self.stdout.write("  previous demo data removed")

        if User.objects.filter(phone__startswith=DEMO_PREFIX).exists():
            self.stdout.write(self.style.WARNING("Demo data already exists. Use --reset to recreate it."))
            return

        def create_people():
            seq = iter(range(1000, 9999))

            def phone():
                return f"{DEMO_PREFIX}{next(seq):04d}"

            if not User.objects.filter(is_superuser=True).exists():
                User.objects.create_superuser(phone="+251900000000", password="Admin@12345", first_name="Platform",
                                              last_name="Admin", email="admin@degaf.com")
                self.stdout.write("  admin  +251900000000 / Admin@12345")

            categories = {c.name: c for c in ServiceCategory.objects.all()}

            # Agencies
            agencies = []
            for name, kind, desc, first, last in AGENCIES:
                owner = User.objects.create_user(phone=phone(), password=PASSWORD, first_name=first, last_name=last,
                                                 role=User.Role.AGENCY, email=f"{first.lower()}@{kind}.demo")
                agencies.append(Agency.objects.create(
                    owner=owner, name=name, agency_type=kind, description=desc, phone=owner.phone,
                    city="Addis Ababa", address=f"{random.choice(SUB_CITIES)}, Addis Ababa",
                    verification_status=VerificationStatus.VERIFIED, verified_at=timezone.now(),
                    license_number=f"AA/{random.randint(10000, 99999)}/2016", founded_year=random.randint(2010, 2022),
                ))
            Subscription.objects.create(user=agencies[0].owner, plan=MembershipPlan.objects.get(slug="agency-gold"),
                                        amount=Decimal("1999")).activate("telebirr")

            # Workers
            workers = []
            for first, last, cat, qual, years, rate, unit, agency_idx, headline, creds in WORKERS:
                user = User.objects.create_user(phone=phone(), password=PASSWORD, first_name=first, last_name=last,
                                                role=User.Role.WORKER, city="Addis Ababa")
                agency = agencies[agency_idx] if agency_idx is not None else None
                profile = WorkerProfile.objects.create(
                    user=user, headline=headline, primary_category=categories[cat], qualification_level=qual,
                    years_of_experience=years, rate=Decimal(rate), price_unit=unit, sub_city=random.choice(SUB_CITIES),
                    agency=agency,
                    employment_type=(agency.agency_type if agency else WorkerProfile.EmploymentType.INDEPENDENT),
                    bio=f"{headline}. {years} years of hands-on experience serving customers in Addis Ababa.",
                    languages=["Amharic", "English"] if qual != "skilled" else ["Amharic"],
                    skills=[cat.lower()], availability_note="Mon–Sat, 8:00–18:00",
                    verification_status=(WorkerProfile.Verification.VERIFIED if creds
                                         else WorkerProfile.Verification.UNVERIFIED),
                )
                profile.categories.add(categories[cat])
                for ctype, title, inst, year in creds:
                    Credential.objects.create(worker=profile, credential_type=ctype, title=title, institution=inst,
                                              year_obtained=year, status=Credential.Status.VERIFIED)
                workers.append(profile)

            plans = {p.slug: p for p in MembershipPlan.objects.filter(audience="worker")}
            for worker, slug in ((workers[0], "worker-gold"), (workers[4], "worker-platinum"),
                                 (workers[1], "worker-silver"), (workers[3], "worker-gold")):
                Subscription.objects.create(user=worker.user, plan=plans[slug],
                                            amount=plans[slug].price_monthly).activate("telebirr")

            # Customers
            customers = [
                User.objects.create_user(phone=phone(), password=PASSWORD, first_name=f, last_name=l,
                                         role=User.Role.CUSTOMER, sub_city=random.choice(SUB_CITIES))
                for f, l in CUSTOMERS
            ]
            return agencies, workers, customers

        agencies, workers, customers = self.step("accounts", create_people)
        self.stdout.write(f"  created {len(agencies)} agencies, {len(workers)} workers, {len(customers)} customers")

        # Bookings & reviews (history)
        today = timezone.localdate()
        def pay_fee(booking, customer):
            """Demo: after the professional accepted, the customer paid the booking fee online (booked)."""
            if booking.status != Booking.Status.AWAITING_PAYMENT:
                return booking
            paid_at = timezone.now()
            payment = Payment.objects.create(
                user=customer, purpose=Payment.Purpose.BOOKING_FEE, booking=booking, amount=booking.commission_amount,
                status=Payment.Status.SUCCESS, paid_at=paid_at, verified_at=paid_at,
                method=random.choice(["telebirr", "cbebirr", "mpesa", "card"]),
                provider_reference=f"AP{random.randint(10**9, 10**10 - 1)}")
            return booking_services.fee_paid(booking, payment)

        def refund_if_due(booking):
            booking.refresh_from_db()
            if booking.fee_status == Booking.FeeStatus.REFUND_DUE:
                booking_services.mark_fee_refunded(booking, None, "Demo refund")

        def bookings_for(worker):
            for i in range(random.randint(3, 9)):
                customer = random.choice(customers)
                booking = booking_services.create_booking(
                    customer, worker, category=worker.primary_category,
                    title=f"{worker.primary_category.name} service",
                    description="Demo booking created by seed_demo.",
                    address=f"{customer.sub_city}, Addis Ababa", scheduled_date=today - timedelta(days=i * 6 + 2),
                    estimated_units=Decimal(random.choice([1, 2, 3, 4])),
                )
                roll = random.random()
                worker_user = worker.user
                if roll < 0.08:  # the professional said no to the request
                    booking_services.transition(booking, worker_user, Booking.Status.DECLINED, note="Fully booked")
                    continue
                # Accepted → the customer paid the booking fee → booked
                booking = booking_services.transition(booking, worker_user, Booking.Status.ACCEPTED)
                booking = pay_fee(booking, customer)
                if roll < 0.14:
                    booking_services.transition(booking, customer, Booking.Status.CANCELLED, note="Plans changed")
                    refund_if_due(booking)
                    continue
                for step in (Booking.Status.ON_THE_WAY, Booking.Status.ARRIVED, Booking.Status.IN_PROGRESS,
                             Booking.Status.COMPLETED):
                    booking = booking_services.transition(booking, worker_user, step)
                if random.random() < 0.6:  # the rest paid online through Chapa
                    booking = booking_services.mark_paid(booking, worker_user, "chapa", allow_online=True)
                    split = random.random() < 0.5
                    Payment.objects.create(
                        user=customer, purpose=Payment.Purpose.BOOKING, booking=booking, amount=booking.balance_due,
                        status=Payment.Status.SUCCESS, paid_at=booking.paid_at,
                        method=random.choice(["telebirr", "cbebirr", "mpesa", "card"]),
                        provider_reference=f"AP{random.randint(10**9, 10**10 - 1)}",
                        charge=(booking.balance_due * Decimal("0.035")).quantize(Decimal("0.01")),
                        verified_at=booking.paid_at, subaccount_id="demo-split" if split else "")
                    Booking.objects.filter(pk=booking.pk).update(
                        payout_status=Booking.PayoutStatus.SPLIT if split else Booking.PayoutStatus.DUE)
                else:
                    booking_services.mark_paid(booking, worker_user, "cash")
                if random.random() < 0.85:
                    rating = random.choices([5, 4, 3], weights=[65, 28, 7])[0]
                    Review.objects.create(
                        booking=booking, reviewer=customer, worker=worker, rating=rating,
                        quality=min(5, rating + random.choice([0, 0, 1])), punctuality=rating,
                        communication=max(3, rating - random.choice([0, 1])), professionalism=rating,
                        comment=random.choice(COMMENTS), would_recommend=rating >= 4,
                    )

        for n, worker in enumerate(workers, 1):
            self.step(f"bookings for {worker.user.full_name}", lambda w=worker: bookings_for(w))
            self.stdout.write(f"  bookings {n}/{len(workers)}: {worker.user.full_name}")

        def drive_to(booking, worker, covered=0.55):
            """Put a booking 'on the way' with a short trail of positions toward the job."""
            booking_services.transition(booking, worker.user, Booking.Status.ON_THE_WAY)
            start = (9.0300, 38.7469)  # Piazza
            dest = (float(booking.latitude), float(booking.longitude))
            now = timezone.now()
            points = 9
            for i in range(points):
                f = covered * i / (points - 1)
                lat = start[0] + (dest[0] - start[0]) * f + random.uniform(-0.0004, 0.0004) * (0 < i < points - 1)
                lng = start[1] + (dest[1] - start[1]) * f
                point = TrackPoint.objects.create(booking=booking, latitude=Decimal(f"{lat:.6f}"),
                                                  longitude=Decimal(f"{lng:.6f}"), heading=120.0, speed=8.5)
                TrackPoint.objects.filter(pk=point.pk).update(recorded_at=now - timedelta(seconds=(points - 1 - i) * 25))
            Booking.objects.filter(pk=booking.pk).update(
                worker_latitude=Decimal(f"{lat:.6f}"), worker_longitude=Decimal(f"{lng:.6f}"), worker_heading=120.0,
                worker_speed=8.5, worker_accuracy=10.0, worker_location_at=now)

        # Open bookings for Sara (customer) so every step can be tried:
        #   Dawit: a new request to accept · Yonas: on the way (live map) · two booked ·
        #   one accepted and waiting for Sara's booking fee (with where the professional is) · one more request
        def upcoming():
            for n, worker in enumerate(workers[:6]):
                booking = booking_services.create_booking(
                    customers[0], worker, category=worker.primary_category,
                    title=f"Upcoming {worker.primary_category.name.lower()} job", address="Bole, Addis Ababa",
                    latitude=Decimal("9.003800"), longitude=Decimal("38.782500"), location_source="map",
                    scheduled_date=today + timedelta(days=3), estimated_units=Decimal("2"),
                )
                if n in (0, 5):
                    continue  # still a request: the professional hasn't answered
                here = {"latitude": 9.0121 + n * 0.002, "longitude": 38.7683 - n * 0.002, "accuracy": 15}
                booking = booking_services.transition(booking, worker.user, Booking.Status.ACCEPTED, location=here)
                if n == 4:
                    continue  # accepted: waiting for Sara to pay the booking fee
                booking = pay_fee(booking, customers[0])
                if n == 1:  # one professional is already driving to the customer, for the live map
                    drive_to(booking, worker)
            for worker in workers:
                worker.refresh_from_db()
                refresh_worker_stats(worker)

        self.step("upcoming bookings", upcoming)

        def locations():
            from apps.core.geo import Source
            from apps.core.locations import apply_location

            for agency in Agency.objects.filter(owner__phone__startswith=DEMO_PREFIX):
                head = agency.address.split(",")[0].strip()
                agency.sub_city = head if head in SUB_CITY_CENTRES else "Bole"
                lat, lng = SUB_CITY_CENTRES[agency.sub_city]
                agency.save(update_fields=["sub_city"])
                apply_location(agency, Source.MAP, lat + random.uniform(-0.004, 0.004), lng + random.uniform(-0.004, 0.004))
            for worker in workers:
                worker.refresh_from_db()
                if worker.agency_id and random.random() < 0.5:
                    apply_location(worker, Source.AGENCY)  # works from the agency office
                elif random.random() < 0.7:
                    lat, lng = SUB_CITY_CENTRES.get(worker.sub_city, (9.0108, 38.7613))
                    apply_location(worker, Source.GPS, lat + random.uniform(-0.012, 0.012), lng + random.uniform(-0.012, 0.012))
                else:
                    apply_location(worker, Source.AREA)

        self.step("map locations", locations)

        def banners():
            from apps.marketing.models import Banner

            if not Banner.objects.exists():
                for data in BANNERS:
                    Banner.objects.create(**data)

        self.step("banners", banners)

        self.stdout.write(self.style.SUCCESS(
            f"✔ Demo ready: {len(agencies)} agencies, {len(workers)} workers, {len(customers)} customers, "
            f"{Booking.objects.count()} bookings, {Review.objects.count()} reviews."
        ))
        self.stdout.write(f"  customer login: {customers[0].phone} / {PASSWORD}")
        self.stdout.write(f"  worker login:   {workers[0].user.phone} / {PASSWORD}")
        self.stdout.write(f"  agency login:   {agencies[0].owner.phone} / {PASSWORD}")
