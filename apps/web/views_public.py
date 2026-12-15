from django.db.models import Avg, Count, Q
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.utils.translation import gettext

from apps.agencies.models import Agency
from apps.bookings.models import Booking
from apps.memberships.models import MembershipPlan
from apps.workers.models import ServiceCategory, WorkerProfile


def landing(request):
    workers = WorkerProfile.objects.public()
    stats = {
        "workers": workers.count(),
        "verified": workers.filter(verification_status=WorkerProfile.Verification.VERIFIED).count(),
        "agencies": Agency.objects.filter(is_active=True).count(),
        "jobs": Booking.objects.filter(status=Booking.Status.COMPLETED).count(),
        "rating": workers.filter(total_reviews__gt=0).aggregate(v=Avg("average_rating"))["v"] or 0,
    }
    categories = ServiceCategory.objects.filter(is_active=True).annotate(
        n=Count("workers", filter=Q(workers__is_active=True), distinct=True)
    )
    top = workers.filter(total_reviews__gt=0).order_by("-is_featured", "-rank_score")[:6]
    plans = MembershipPlan.objects.filter(is_active=True, audience=MembershipPlan.Audience.WORKER)
    return render(request, "web/landing.html", {
        "stats": stats, "categories": categories, "top": top, "plans": plans,
    })


def not_found(request, exception=None):
    if request.path.startswith("/api/"):
        # The app expects JSON, never an HTML page.
        return JsonResponse({"detail": f"Unknown API address: {request.path}", "code": "not_found_url"}, status=404)
    return render(request, "web/error.html", {"code": 404, "title": "Page not found",
                  "message": "The page you are looking for doesn't exist or was moved."}, status=404)


def server_error(request):
    if request.path.startswith("/api/"):
        return JsonResponse({"detail": gettext("Server error. Please try again."), "code": "server_error"}, status=500)
    return render(request, "web/error.html", {"code": 500, "title": "Something went wrong",
                  "message": "Our team has been notified. Please try again in a moment."}, status=500)


@csrf_exempt
def api_not_found(request, *args, **kwargs):
    return JsonResponse({"detail": f"Unknown API address: {request.path}", "code": "not_found_url"}, status=404)


LEGAL_UPDATED = "8 December 2026"


def _legal(request, template, title, **extra):
    from django.conf import settings

    return render(request, f"web/legal/{template}.html", {
        "page_title": title, "updated": LEGAL_UPDATED, "support_email": settings.SUPPORT_EMAIL,
        "support_phone": settings.SUPPORT_PHONE, **extra,
    })


def privacy(request):
    return _legal(request, "privacy", "Privacy Policy")


def terms(request):
    return _legal(request, "terms", "Terms of Service")


def support(request):
    return _legal(request, "support", "Help & Support")


def delete_account_request(request):
    """Public page Google Play links to: how to delete an account, plus a request form."""
    import logging

    from apps.accounts.pin import normalize_phone
    from apps.notifications.services import notify
    from apps.accounts.models import User

    ctx = {"sent": False, "phone": "", "error": ""}
    if request.method == "POST":
        phone = normalize_phone(request.POST.get("phone"))
        ctx["phone"] = request.POST.get("phone", "")
        if not phone:
            ctx["error"] = "Enter a valid Ethiopian phone number."
        else:
            logging.getLogger("degaf.deletion").warning("Account deletion requested on the web for %s: %s",
                                                         phone, request.POST.get("reason", "")[:300])
            for admin in User.objects.filter(is_staff=True, is_active=True):
                notify(admin, "Account deletion request", "%(phone)s asked to delete their account on the website.",
                       kind="system", data={"phone": phone}, params={"phone": phone})
            ctx["sent"] = True  # same answer whether or not the number exists (privacy)
    return _legal(request, "delete", "Delete your Degaf account", **ctx)
