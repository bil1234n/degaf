"""Business logic for worker statistics, success rate and search ranking."""
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Avg, Count, Q

from apps.memberships.models import active_plan_for

TWO_PLACES = Decimal("0.01")


def _d(value):
    return Decimal(str(value or 0)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def compute_rank_score(worker, plan=None):
    """Score used for "Recommended" ordering.

    Combines quality (rating, weighted by review volume), reliability
    (success rate), experience, trust (verification, credentials) and the
    worker's membership boost.
    """
    plan = plan if plan is not None else active_plan_for(worker.user)
    reviews_weight = min(worker.total_reviews, 50) / 50  # confidence 0..1
    rating_part = float(worker.average_rating) * 12 * (0.4 + 0.6 * reviews_weight)  # max 60
    success_part = float(worker.success_rate) * 0.2  # max 20
    experience_part = min(worker.years_of_experience, 15) * 0.4 + min(worker.completed_jobs, 200) * 0.03  # max 12
    trust_part = (6 if worker.is_verified else 0) + (2 if worker.has_formal_education else 0)
    boost = plan.priority_boost if plan else 0
    if worker.is_featured:
        boost += 5
    return _d(rating_part + success_part + experience_part + trust_part + boost)


def refresh_worker_stats(worker):
    """Recalculate rating, booking counts, success rate and rank score."""
    from apps.bookings.models import Booking
    from apps.reviews.models import Review

    S = Booking.Status
    agg = Booking.objects.filter(worker=worker).aggregate(
        total=Count("id"),
        completed=Count("id", filter=Q(status=S.COMPLETED)),
        cancelled=Count("id", filter=Q(status=S.CANCELLED)),
        worker_failed=Count(
            "id",
            filter=Q(status=S.CANCELLED, cancelled_by=Booking.CancelledBy.WORKER, accepted_at__isnull=False)
            # A problem the professional reported themselves (e.g. an unpaid job) doesn't count against them.
            | (Q(status=S.DISPUTED) & ~Q(disputed_by=Booking.CancelledBy.WORKER)),
        ),
    )
    reviews = Review.objects.filter(worker=worker, is_visible=True).aggregate(avg=Avg("rating"), n=Count("id"))

    committed = agg["completed"] + agg["worker_failed"]
    worker.total_bookings = agg["total"]
    worker.completed_jobs = agg["completed"]
    worker.cancelled_jobs = agg["cancelled"]
    worker.success_rate = _d(agg["completed"] * 100 / committed) if committed else Decimal("0")
    worker.average_rating = _d(reviews["avg"])
    worker.total_reviews = reviews["n"]
    plan = active_plan_for(worker.user)
    worker.is_featured = bool(plan and plan.featured_listing)
    worker.rank_score = compute_rank_score(worker, plan)
    worker.save(
        update_fields=[
            "total_bookings", "completed_jobs", "cancelled_jobs", "success_rate", "average_rating",
            "total_reviews", "is_featured", "rank_score", "updated_at",
        ]
    )
    if worker.agency_id:
        refresh_agency_stats(worker.agency)
    return worker


def refresh_agency_stats(agency):
    from apps.bookings.models import Booking
    from apps.reviews.models import Review

    reviews = Review.objects.filter(booking__agency=agency, is_visible=True).aggregate(avg=Avg("rating"), n=Count("id"))
    agency.average_rating = _d(reviews["avg"])
    agency.total_reviews = reviews["n"]
    agency.completed_jobs = Booking.objects.filter(agency=agency, status=Booking.Status.COMPLETED).count()
    agency.save(update_fields=["average_rating", "total_reviews", "completed_jobs", "updated_at"])
    return agency


def refresh_verification(worker):
    """Mark a worker verified once an admin approves at least one credential.

    Admins can also verify skilled workers (no certificate) directly from the
    admin panel after checking their ID document.
    """
    from .models import Credential, WorkerProfile

    if worker.verification_status == WorkerProfile.Verification.REJECTED:
        return worker
    has_verified_credential = worker.credentials.filter(status=Credential.Status.VERIFIED).exists()
    if has_verified_credential and worker.verification_status != WorkerProfile.Verification.VERIFIED:
        worker.verification_status = WorkerProfile.Verification.VERIFIED
        worker.save(update_fields=["verification_status", "updated_at"])
        refresh_worker_stats(worker)
    return worker


def touch_presence(worker, force=False):
    """Remember that the professional's app is open (shown to customers as "Online now")."""
    from django.utils import timezone

    now = timezone.now()
    if force or worker.last_seen_at is None or (now - worker.last_seen_at).total_seconds() > 30:
        type(worker).objects.filter(pk=worker.pk).update(last_seen_at=now)
        worker.last_seen_at = now
    return worker


ONLINE_MINUTES = 10


def presence_of(worker, busy=None):
    """online · busy (on a job right now) · away (app closed, shows last seen) · offline (not taking jobs)."""
    from django.utils import timezone

    if not worker.is_available:
        state = "offline"
    else:
        if busy is None:
            busy = worker.bookings.filter(status__in=("on_the_way", "arrived", "in_progress")).exists()
        recent = worker.last_seen_at and (timezone.now() - worker.last_seen_at).total_seconds() < ONLINE_MINUTES * 60
        state = "busy" if busy else ("online" if recent else "away")
    return {"state": state, "last_seen_at": worker.last_seen_at}
