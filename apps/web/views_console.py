"""Degaf staff console: a branded operations dashboard for platform admins."""
from datetime import timedelta
from functools import wraps
from urllib.parse import urlencode

from django import forms
from django.conf import settings
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.agencies.models import Agency, AgencyInvitation, VerificationStatus
from apps.bookings import services as booking_services
from apps.bookings.models import Booking
from apps.memberships.models import MembershipPlan, Subscription
from apps.notifications.services import notify, word
from apps.payments.models import ManualPayment, Payment
from apps.reviews.models import Review
from apps.workers.models import Credential, ServiceCategory, WorkerProfile
from apps.workers.services import refresh_verification, refresh_worker_stats

from . import search
from .forms import LoginForm, ProfileForm, UserCreateForm, UserEditForm

PAGE_SIZE = 20
STATUS_COLORS = {
    "pending": "#F0A020", "accepted": "#2F80ED", "in_progress": "#7B61FF", "payment_due": "#B7791F",
    "completed": "#1FA971",
    "declined": "#E5484D", "cancelled": "#9AA4B2", "disputed": "#B42318",
}


# --------------------------------------------------------------------------- helpers
def staff_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"/console/login/?next={request.path}")
        if not request.user.is_staff:
            messages.error(request, _("Your account does not have access to the console."))
            logout(request)
            return redirect("console:login")
        return view(request, *args, **kwargs)
    return wrapper


def paginate(request, qs):
    return Paginator(qs, PAGE_SIZE).get_page(request.GET.get("page"))


def back(request, fallback):
    return redirect(request.POST.get("next") or request.META.get("HTTP_REFERER") or fallback)


def counts():
    """Badge counters shown in the sidebar."""
    return {
        "pending_credentials": Credential.objects.filter(status=Credential.Status.PENDING).count(),
        "pending_agencies": Agency.objects.filter(verification_status=VerificationStatus.PENDING).count(),
        "disputes": Booking.objects.filter(status=Booking.Status.DISPUTED).count(),
        "pending_subs": Subscription.objects.filter(status=Subscription.Status.PENDING_PAYMENT).count(),
        "money_due": Booking.objects.filter(Q(fee_status=Booking.FeeStatus.REFUND_DUE) |
                                            Q(payout_status=Booking.PayoutStatus.DUE)).count(),
        "manual_waiting": ManualPayment.objects.filter(payee__isnull=True,
                                                       status__in=ManualPayment.OPEN_STATUSES).count(),
    }


def page(request, template, context):
    context.setdefault("nav", counts())
    return render(request, f"console/{template}", context)


# --------------------------------------------------------------------------- auth
def login_view(request):
    if request.user.is_authenticated and request.user.is_staff:
        return redirect("console:dashboard")
    form = LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = authenticate(request, username=form.cleaned_data["identifier"], password=form.cleaned_data["password"])
        if user is None:
            form.add_error(None, _("Incorrect phone/email or password."))
        elif not user.is_staff:
            form.add_error(None, _("This account is not a staff account. Use the mobile app instead."))
        else:
            login(request, user)
            response = redirect(request.GET.get("next") or "console:dashboard")
            if settings.LANGUAGE_COOKIE_NAME not in request.COOKIES and user.language in dict(settings.LANGUAGES):
                response.set_cookie(settings.LANGUAGE_COOKIE_NAME, user.language, max_age=31536000, samesite="Lax")
            return response
    return render(request, "console/login.html", {"form": form})


@require_POST
def logout_view(request):
    logout(request)
    messages.success(request, _("You have been signed out."))
    return redirect("console:login")


# --------------------------------------------------------------------------- dashboard
@staff_required
def dashboard(request):
    now = timezone.now()
    today = timezone.localdate()
    completed = Booking.objects.filter(status=Booking.Status.COMPLETED)
    month_start = today.replace(day=1)
    money = completed.aggregate(gmv=Sum("final_price"))
    fees = Booking.objects.filter(fee_status=Booking.FeeStatus.PAID).aggregate(v=Sum("commission_amount"))
    month = completed.filter(completed_at__date__gte=month_start).aggregate(gmv=Sum("final_price"))

    kpis = {
        "customers": User.objects.filter(role=User.Role.CUSTOMER).count(),
        "workers": WorkerProfile.objects.count(),
        "verified": WorkerProfile.objects.filter(verification_status=WorkerProfile.Verification.VERIFIED).count(),
        "agencies": Agency.objects.count(),
        "bookings": Booking.objects.count(),
        "active_bookings": Booking.objects.filter(status__in=Booking.ACTIVE_STATUSES).count(),
        "completed": completed.count(),
        "gmv": money["gmv"] or 0,
        "fees": fees["v"] or 0,
        "month_gmv": month["gmv"] or 0,
        "subscriptions": Subscription.objects.filter(status=Subscription.Status.ACTIVE).exclude(amount=0).count(),
        "new_users_week": User.objects.filter(date_joined__gte=now - timedelta(days=7)).count(),
    }

    # Bookings per day, last 14 days
    start = today - timedelta(days=13)
    per_day = {
        row["d"]: row["n"]
        for row in Booking.objects.filter(created_at__date__gte=start)
        .values(d=TruncDate("created_at"))
        .annotate(n=Count("id"))
    }
    days = [start + timedelta(days=i) for i in range(14)]
    peak = max([per_day.get(d, 0) for d in days] + [1])
    chart = [{"label": d.strftime("%d %b"), "short": d.strftime("%d"), "n": per_day.get(d, 0),
              "h": round(per_day.get(d, 0) * 100 / peak)} for d in days]

    # Status breakdown (donut)
    status_rows = Booking.objects.values("status").annotate(n=Count("id"))
    total = sum(r["n"] for r in status_rows) or 1
    labels = dict(Booking.Status.choices)
    breakdown, acc, stops = [], 0, []
    for r in sorted(status_rows, key=lambda r: -r["n"]):
        share = r["n"] * 100 / total
        color = STATUS_COLORS.get(r["status"], "#9AA4B2")
        stops.append(f"{color} {acc:.2f}% {acc + share:.2f}%")
        acc += share
        breakdown.append({"label": labels.get(r["status"], r["status"]), "n": r["n"], "color": color,
                          "pct": round(share)})
    donut = "conic-gradient(" + ", ".join(stops) + ")" if stops else "conic-gradient(#E6EAF2 0 100%)"

    top_categories = (ServiceCategory.objects.annotate(n=Count("bookings")).filter(n__gt=0).order_by("-n")[:6])
    top_max = max([c.n for c in top_categories] + [1])

    hour = timezone.localtime().hour
    greeting = _("Good morning") if hour < 12 else _("Good afternoon") if hour < 17 else _("Good evening")
    return page(request, "dashboard.html", {
        "greeting": greeting, "kpis": kpis, "chart": chart, "chart_total": sum(c["n"] for c in chart), "breakdown": breakdown,
        "donut": donut, "booking_total": total if status_rows else 0,
        "top_categories": top_categories, "top_max": top_max,
        "recent": Booking.objects.select_related("customer", "worker__user", "category")[:8],
        "queue_credentials": Credential.objects.filter(status=Credential.Status.PENDING)
        .select_related("worker__user")[:5],
        "top_workers": WorkerProfile.objects.public().filter(total_reviews__gt=0).order_by("-rank_score")[:5],
    })


# --------------------------------------------------------------------------- search
QUICK_LIMIT = 5


@staff_required
def quick_search(request):
    """Top search bar: best matches across bookings, professionals, agencies, users and payments (JSON).

    Called while the person types; each group links to its full list filtered by the same words.
    """
    from django.http import JsonResponse
    from django.urls import reverse

    from .templatetags.degaf import STATUS_TONES

    q = search.clean_query(request.GET.get("q"))
    if not q:
        return JsonResponse({"q": q, "groups": [], "total": 0})

    def tone(value):
        return STATUS_TONES.get(str(value), "muted")

    def group(key, label, list_url, qs, item):
        total = qs.count()
        if not total:
            return None
        return {"key": key, "label": str(label), "total": total, "more": f"{reverse(list_url)}?{urlencode({'q': q})}",
                "items": [item(obj) for obj in qs[:QUICK_LIMIT]]}

    def booking_item(b):
        return {"title": f"{b.reference} · {b.title}", "url": reverse("console:booking", args=[b.pk]),
                "subtitle": f"{b.customer.full_name} → {b.worker.user.full_name}", "icon": "calendar-outline",
                "badge": {"text": str(b.get_status_display()), "tone": tone(b.status)}}

    def worker_item(w):
        service = w.primary_category.name if w.primary_category else ""
        return {"title": w.user.full_name, "url": reverse("console:worker", args=[w.pk]), "icon": "construct-outline",
                "subtitle": " · ".join(x for x in (w.user.phone, service, w.agency.name if w.agency else "") if x),
                "badge": {"text": str(w.get_verification_status_display()), "tone": tone(w.verification_status)}}

    def agency_item(a):
        return {"title": a.name, "url": reverse("console:agency", args=[a.pk]), "icon": "business-outline",
                "subtitle": " · ".join(x for x in (a.owner.full_name, a.owner.phone, a.city) if x),
                "badge": {"text": str(a.get_verification_status_display()), "tone": tone(a.verification_status)}}

    def user_item(u):
        return {"title": u.full_name, "url": reverse("console:user-edit", args=[u.pk]), "icon": "person-outline",
                "subtitle": " · ".join(x for x in (u.phone, u.email or "", u.sub_city or u.city) if x),
                "badge": {"text": str(u.get_role_display()), "tone": "muted" if u.is_active else "danger"}}

    def payment_item(p):
        return {"title": f"{p.tx_ref} · {p.amount:,.0f} {p.currency}", "url": reverse("console:payment", args=[p.tx_ref]),
                "subtitle": " · ".join(x for x in (p.user.full_name, str(p.get_purpose_display()),
                                                   p.booking.reference if p.booking_id else "") if x),
                "icon": "card-outline", "badge": {"text": str(p.get_status_display()), "tone": tone(p.status)}}

    groups = [
        group("bookings", _l("Bookings"), "console:bookings",
              search.apply(Booking.objects.select_related("customer", "worker__user"), q,
                           search.BOOKING_FIELDS, search.BOOKING_PHONES).order_by("-created_at"), booking_item),
        group("workers", _l("Professionals"), "console:workers",
              search.apply(WorkerProfile.objects.select_related("user", "primary_category", "agency"), q,
                           search.WORKER_FIELDS, search.WORKER_PHONES).order_by("-rank_score"), worker_item),
        group("agencies", _l("Agencies & companies"), "console:agencies",
              search.apply(Agency.objects.select_related("owner"), q, search.AGENCY_FIELDS,
                           search.AGENCY_PHONES).order_by("name"), agency_item),
        group("users", _l("All users"), "console:users",
              search.apply(User.objects.all(), q, search.USER_FIELDS, search.USER_PHONES).order_by("-date_joined"),
              user_item),
        group("payments", _l("Payments"), "console:payments",
              search.apply(Payment.objects.select_related("user", "booking"), q, search.PAYMENT_FIELDS,
                           search.PAYMENT_PHONES).order_by("-created_at"), payment_item),
    ]
    groups = [g for g in groups if g]
    return JsonResponse({"q": q, "groups": groups, "total": sum(g["total"] for g in groups)})


# --------------------------------------------------------------------------- workers
@staff_required
def workers(request):
    qs = WorkerProfile.objects.select_related("user", "primary_category", "agency").order_by("-created_at")
    q = search.clean_query(request.GET.get("q"))
    qs = search.apply(qs, q, search.WORKER_FIELDS, search.WORKER_PHONES)
    for key in ("verification_status", "qualification_level", "employment_type"):
        if request.GET.get(key):
            qs = qs.filter(**{key: request.GET[key]})
    if request.GET.get("category"):
        qs = qs.filter(primary_category__slug=request.GET["category"])
    sort = request.GET.get("sort", "-created_at")
    if sort in ("-created_at", "-average_rating", "-completed_jobs", "-success_rate", "-rank_score"):
        qs = qs.order_by(sort)
    return page(request, "workers.html", {
        "page_obj": paginate(request, qs), "q": q, "total": qs.count(),
        "categories": ServiceCategory.objects.all(),
        "verification_choices": WorkerProfile.Verification.choices,
        "qualification_choices": WorkerProfile.Qualification.choices,
        "employment_choices": WorkerProfile.EmploymentType.choices,
    })


def _map_pin(obj, user):
    from .views_manage import _pin

    return _pin(obj, user)


@staff_required
def worker_detail(request, pk):
    worker = get_object_or_404(WorkerProfile.objects.select_related("user", "agency", "primary_category"), pk=pk)
    from apps.memberships.models import active_plan_for

    return page(request, "worker_detail.html", {
        "w": worker,
        "plan": active_plan_for(worker.user),
        "credentials": worker.credentials.all(),
        "bookings": worker.bookings.select_related("customer", "category")[:10],
        "reviews": worker.reviews.select_related("reviewer")[:8],
        "portfolio": worker.portfolio.all()[:8],
        "pin": _map_pin(worker, worker.user),
    })


@staff_required
@require_POST
def worker_action(request, pk, action):
    worker = get_object_or_404(WorkerProfile, pk=pk)
    V = WorkerProfile.Verification
    if action == "verify":
        worker.verification_status = V.VERIFIED
        worker.save(update_fields=["verification_status", "updated_at"])
        refresh_worker_stats(worker)
        notify(worker.user, "You're verified!", "Your profile now shows the verified badge.", kind="verification")
        messages.success(request, _("%(name)s is now verified.") % {"name": worker.user.full_name})
    elif action == "reject":
        worker.verification_status = V.REJECTED
        worker.save(update_fields=["verification_status", "updated_at"])
        reason = request.POST.get("reason", "").strip()
        notify(worker.user, "Verification not approved", "%(reason)s" if reason else "Please upload clearer documents.",
               kind="verification", params={"reason": reason} if reason else None)
        messages.warning(request, _("Verification rejected for %(name)s.") % {"name": worker.user.full_name})
    elif action == "toggle-active":
        worker.is_active = not worker.is_active
        worker.save(update_fields=["is_active", "updated_at"])
        messages.success(request, _("Profile activated.") if worker.is_active else _("Profile suspended."))
    elif action == "recalculate":
        refresh_worker_stats(worker)
        messages.success(request, _("Rating, success rate and ranking recalculated."))
    return back(request, "console:workers")


# --------------------------------------------------------------------------- credentials
@staff_required
def credentials(request):
    status = request.GET.get("status", "pending")
    qs = Credential.objects.select_related("worker__user", "reviewed_by").order_by("-created_at")
    if status != "all":
        qs = qs.filter(status=status)
    return page(request, "credentials.html", {"page_obj": paginate(request, qs), "status": status})


@staff_required
@require_POST
def credential_action(request, pk, action):
    credential = get_object_or_404(Credential.objects.select_related("worker__user"), pk=pk)
    credential.reviewed_by = request.user
    credential.reviewed_at = timezone.now()
    if action == "approve":
        credential.status = Credential.Status.VERIFIED
        credential.rejection_reason = ""
        credential.save()
        refresh_verification(credential.worker)
        notify(credential.worker.user, "Credential approved", "“%(title)s” has been verified.",
               kind="verification", data={"credential_id": credential.id}, params={"title": credential.title})
        messages.success(request, _("Approved “%(title)s”.") % {"title": credential.title})
    elif action == "reject":
        credential.status = Credential.Status.REJECTED
        typed = request.POST.get("reason", "").strip()[:255]
        credential.rejection_reason = typed or "Document could not be verified."
        credential.save()
        notify(credential.worker.user, "Credential not approved", "%(reason)s" if typed else "Document could not be verified.",
               kind="verification", data={"credential_id": credential.id}, params={"reason": typed} if typed else None)
        messages.warning(request, _("Rejected “%(title)s”.") % {"title": credential.title})
    return back(request, "console:credentials")


# --------------------------------------------------------------------------- agencies
@staff_required
def agencies(request):
    qs = Agency.objects.select_related("owner").annotate(n_workers=Count("workers")).order_by("-created_at")
    q = search.clean_query(request.GET.get("q"))
    qs = search.apply(qs, q, search.AGENCY_FIELDS, search.AGENCY_PHONES)
    if request.GET.get("status"):
        qs = qs.filter(verification_status=request.GET["status"])
    if request.GET.get("type"):
        qs = qs.filter(agency_type=request.GET["type"])
    return page(request, "agencies.html", {"page_obj": paginate(request, qs), "q": q,
                                            "status_choices": VerificationStatus.choices})


@staff_required
def agency_detail(request, pk):
    agency = get_object_or_404(Agency.objects.select_related("owner"), pk=pk)
    from apps.memberships.models import active_plan_for

    return page(request, "agency_detail.html", {
        "a": agency, "plan": active_plan_for(agency.owner),
        "team": agency.workers.select_related("user", "primary_category"),
        "bookings": agency.bookings.select_related("customer", "worker__user", "category")[:10],
        "invitations": agency.invitations.select_related("worker__user")[:10],
        "pin": _map_pin(agency, None),
    })


@staff_required
@require_POST
def agency_action(request, pk, action):
    agency = get_object_or_404(Agency, pk=pk)
    if action == "verify":
        agency.verification_status = VerificationStatus.VERIFIED
        agency.verified_at = timezone.now()
        agency.rejection_reason = ""
        agency.save()
        notify(agency.owner, "Agency verified", "%(agency)s is now a verified agency.", kind="verification",
               params={"agency": agency.name})
        messages.success(request, _("%(name)s verified.") % {"name": agency.name})
    elif action == "reject":
        agency.verification_status = VerificationStatus.REJECTED
        agency.rejection_reason = request.POST.get("reason", "")[:255]
        agency.save()
        notify(agency.owner, "Agency verification not approved",
               "%(reason)s" if agency.rejection_reason else "Please contact support.",
               kind="verification", params={"reason": agency.rejection_reason} if agency.rejection_reason else None)
        messages.warning(request, _("%(name)s rejected.") % {"name": agency.name})
    elif action == "toggle-active":
        agency.is_active = not agency.is_active
        agency.save(update_fields=["is_active", "updated_at"])
        messages.success(request, (_("%(name)s activated.") if agency.is_active else _("%(name)s suspended.")) % {"name": agency.name})
    return back(request, "console:agencies")


# --------------------------------------------------------------------------- bookings
@staff_required
def bookings(request):
    qs = Booking.objects.select_related("customer", "worker__user", "category", "agency").order_by("-created_at")
    q = search.clean_query(request.GET.get("q"))
    qs = search.apply(qs, q, search.BOOKING_FIELDS, search.BOOKING_PHONES)
    status = request.GET.get("status", "")
    if status:
        qs = qs.filter(status=status)
    if request.GET.get("payment"):
        qs = qs.filter(payment_status=request.GET["payment"])
    money_filter = request.GET.get("money", "")
    if money_filter == "refund_due":
        qs = qs.filter(fee_status=Booking.FeeStatus.REFUND_DUE)
    elif money_filter == "payout_due":
        qs = qs.filter(payout_status=Booking.PayoutStatus.DUE)
    if request.GET.get("category"):
        qs = qs.filter(category__slug=request.GET["category"])
    tabs = [("", "All", Booking.objects.count())] + [
        (value, label, n) for value, label in Booking.Status.choices
        for n in [Booking.objects.filter(status=value).count()]
    ]
    return page(request, "bookings.html", {
        "page_obj": paginate(request, qs), "q": q, "status": status, "tabs": tabs, "money": money_filter,
        "refunds_due": Booking.objects.filter(fee_status=Booking.FeeStatus.REFUND_DUE).count(),
        "payouts_due": Booking.objects.filter(payout_status=Booking.PayoutStatus.DUE).count(),
        "categories": ServiceCategory.objects.all(),
    })


@staff_required
def booking_detail(request, pk):
    booking = get_object_or_404(
        Booking.objects.select_related("customer", "worker__user", "category", "agency"), pk=pk)
    review = Review.objects.filter(booking=booking).first()
    worker = booking.worker
    return page(request, "booking_detail.html", {
        "b": booking, "events": booking.events.select_related("actor"), "review": review,
        "can_cancel": booking.status in Booking.CANCELLABLE_STATUSES,
        "can_pay": booking.status in Booking.WORK_DONE_STATUSES and booking.payment_status == "unpaid",
        "payment_methods": Booking.PaymentMethod.choices,
        "online_payments": booking.payments.order_by("-created_at")[:6],
        "manual_payments": booking.manual_payments.select_related("payee").order_by("-created_at")[:6],
        "job_point": [float(booking.latitude), float(booking.longitude)] if booking.latitude is not None else None,
        "pro_pin": {"photo": worker.user.avatar.url if worker.user.avatar else None,
                    "initials": "".join(p[0] for p in worker.user.full_name.split()[:2]).upper(),
                    "color": worker.primary_category.color if worker.primary_category else "#0F1D40",
                    "name": worker.user.first_name},
    })


@staff_required
def booking_tracking(request, pk):
    """Live position of the professional for the console map (JSON, polled every few seconds)."""
    from django.http import JsonResponse

    booking = get_object_or_404(Booking.objects.select_related("worker__user"), pk=pk)
    data = booking_services.tracking_payload(booking)
    for key in ("on_the_way_at", "arrived_at"):
        data[key] = data[key].isoformat() if data[key] else None
    data["worker"]["updated_at"] = data["worker"]["updated_at"].isoformat() if data["worker"]["updated_at"] else None
    return JsonResponse(data)


@staff_required
@require_POST
def booking_action(request, pk, action):
    booking = get_object_or_404(Booking, pk=pk)
    try:
        if action == "cancel":
            booking_services.transition(booking, request.user, Booking.Status.CANCELLED,
                                        note=request.POST.get("reason", "Cancelled by Degaf support"))
            messages.success(request, _("%(ref)s cancelled.") % {"ref": booking.reference})
        elif action == "pay":
            booking_services.mark_paid(booking, request.user, request.POST.get("method", "cash"))
            messages.success(request, _("Payment recorded for %(ref)s.") % {"ref": booking.reference})
        elif action == "refund":
            if booking.fee_status == Booking.FeeStatus.PAID:  # staff chose to give a paid fee back
                booking.fee_status = Booking.FeeStatus.REFUND_DUE
                booking.fee_refund_note = "Refund approved by Degaf staff"
                booking.save(update_fields=["fee_status", "fee_refund_note", "updated_at"])
            booking = booking_services.try_refund(booking, request.user)
            if booking.fee_status == Booking.FeeStatus.REFUNDED:
                messages.success(request, _("Booking fee refunded for %(ref)s.") % {"ref": booking.reference})
            else:
                messages.error(request, booking.fee_refund_note or _("Chapa could not refund this payment. "
                                                                     "Refund it in the Chapa dashboard, then mark it refunded."))
        elif action == "refunded":
            if booking.fee_status != Booking.FeeStatus.REFUND_DUE:
                raise ValueError(_("This booking fee is not waiting for a refund."))
            booking_services.mark_fee_refunded(booking, request.user, request.POST.get("note", "Refunded by Degaf staff"))
            messages.success(request, _("Booking fee marked as refunded."))
        elif action == "payout":
            if booking.payout_status != Booking.PayoutStatus.DUE:
                raise ValueError(_("Nothing to pay out for this booking."))
            booking.payout_status = Booking.PayoutStatus.PAID
            booking.payout_paid_at = timezone.now()
            booking.payout_reference = request.POST.get("reference", "")[:80]
            booking.save(update_fields=["payout_status", "payout_paid_at", "payout_reference", "updated_at"])
            booking.events.create(from_status=booking.status, to_status=booking.status, actor=request.user,
                                  note=f"Paid out {booking.balance_due} ETB to the professional")
            messages.success(request, _("Payout recorded for %(ref)s.") % {"ref": booking.reference})
    except Exception as exc:  # noqa: BLE001 - show business-rule errors to staff
        detail = getattr(exc, "detail", None) or str(exc)
        messages.error(request, detail if isinstance(detail, str) else str(detail))
    return back(request, "console:bookings")


# --------------------------------------------------------------------------- users
@staff_required
def users(request):
    qs = User.objects.select_related("worker_profile", "owned_agency").order_by("-date_joined")
    q = search.clean_query(request.GET.get("q"))
    qs = search.apply(qs, q, search.USER_FIELDS, search.USER_PHONES)
    role = request.GET.get("role", "")
    if role:
        qs = qs.filter(role=role)
    qs = qs.annotate(n_bookings=Count("bookings", distinct=True))
    role_tabs = [("", "All", User.objects.count())] + [
        (value, label, User.objects.filter(role=value).count()) for value, label in User.Role.choices
    ]
    return page(request, "users.html", {"page_obj": paginate(request, qs), "q": q, "role": role,
                                         "role_tabs": role_tabs})


@staff_required
@require_POST
def user_action(request, pk, action):
    user = get_object_or_404(User, pk=pk)
    if action == "toggle-active":
        if user == request.user:
            messages.error(request, _("You cannot deactivate your own account."))
        else:
            user.is_active = not user.is_active
            user.save(update_fields=["is_active"])
            messages.success(request, (_("%(name)s activated.") if user.is_active else _("%(name)s deactivated.")) % {"name": user.full_name})
    return back(request, "console:users")


# --------------------------------------------------------------------------- reviews
@staff_required
def reviews(request):
    qs = Review.objects.select_related("reviewer", "worker__user", "booking__category").order_by("-created_at")
    if request.GET.get("rating", "") in ("1", "2", "3", "4", "5"):
        qs = qs.filter(rating=request.GET["rating"])
    vis = request.GET.get("visibility", "")
    if vis == "hidden":
        qs = qs.filter(is_visible=False)
    elif vis == "visible":
        qs = qs.filter(is_visible=True)
    dist = {r["rating"]: r["n"] for r in Review.objects.values("rating").annotate(n=Count("id"))}
    total = sum(dist.values()) or 1
    distribution = [{"stars": s, "n": dist.get(s, 0), "pct": round(dist.get(s, 0) * 100 / total)}
                    for s in (5, 4, 3, 2, 1)]
    return page(request, "reviews.html", {"page_obj": paginate(request, qs), "distribution": distribution,
                                           "total_reviews": sum(dist.values()), "rating": request.GET.get("rating", ""),
                                           "visibility": vis, "star_options": ["5", "4", "3", "2", "1"]})


@staff_required
@require_POST
def review_toggle(request, pk):
    review = get_object_or_404(Review, pk=pk)
    review.is_visible = not review.is_visible
    review.save(update_fields=["is_visible", "updated_at"])  # signal refreshes the worker rating
    messages.success(request, _("Review shown; rating recalculated.") if review.is_visible else _("Review hidden; rating recalculated."))
    return back(request, "console:reviews")


# --------------------------------------------------------------------------- memberships
@staff_required
def memberships(request):
    status = request.GET.get("status", "")
    subs = Subscription.objects.select_related("user", "plan").order_by("-created_at")
    if status:
        subs = subs.filter(status=status)
    plans = MembershipPlan.objects.annotate(
        active=Count("subscriptions", filter=Q(subscriptions__status=Subscription.Status.ACTIVE))
    ).order_by("-audience", "sort_order", "price_monthly")
    revenue = Subscription.objects.filter(status=Subscription.Status.ACTIVE).aggregate(v=Sum("amount"))["v"] or 0
    return page(request, "memberships.html", {
        "plans": plans, "page_obj": paginate(request, subs), "status": status, "revenue": revenue,
        "status_choices": Subscription.Status.choices,
    })


@staff_required
@require_POST
def subscription_action(request, pk, action):
    sub = get_object_or_404(Subscription.objects.select_related("plan", "user"), pk=pk)
    if action == "activate":
        sub.activate(sub.payment_method)
        notify(sub.user, "Membership activated", "Your %(plan)s membership is now active.", kind="membership",
               params={"plan": word(sub.plan.name)})
        messages.success(request, _("%(plan)s activated for %(name)s.") % {"plan": sub.plan.name, "name": sub.user.full_name})
    elif action == "cancel":
        sub.status = Subscription.Status.CANCELLED
        sub.save(update_fields=["status", "updated_at"])
        messages.warning(request, _("Subscription cancelled."))
    return back(request, "console:memberships")


# --------------------------------------------------------------------------- categories
# Curated icons offered in the console icon picker (Ionicons names).
CATEGORY_ICONS = [
    "color-palette", "brush", "construct", "hammer", "build", "car", "car-sport", "bicycle", "bus", "flash",
    "bulb", "water", "home", "business", "sparkles", "leaf", "flower", "camera", "videocam", "musical-notes",
    "happy", "heart", "medkit", "fitness", "school", "book", "laptop", "phone-portrait", "tv", "shirt",
    "cut", "restaurant", "cafe", "gift", "balloon", "paw", "trash", "snow", "thermometer", "key",
    "shield-checkmark", "people", "briefcase", "cube", "bed", "basket", "pizza", "airplane", "boat", "storefront",
]


class CategoryForm(forms.ModelForm):
    class Meta:
        model = ServiceCategory
        fields = ("name", "name_am", "name_om", "name_ar", "description", "image", "icon", "color", "booking_fee_percent",
                  "sort_order", "is_active")
        widgets = {"color": forms.TextInput(attrs={"type": "color"}),
                   "name_ar": forms.TextInput(attrs={"dir": "rtl"}),
                   "description": forms.TextInput(),
                   "image": forms.ClearableFileInput(attrs={"accept": "image/*"})}
        labels = {"name": _l("Name (English)"), "name_am": _l("Name (Amharic)"), "name_om": _l("Name (Afaan Oromo)"),
                  "name_ar": _l("Name (Arabic)"), "description": _l("Short description"),
                  "icon": _l("Icon"), "color": _l("Color"), "sort_order": _l("Display order"), "is_active": _l("Visible"),
                  "image": _l("Illustration"), "booking_fee_percent": _l("Booking fee %")}
        help_texts = {"icon": _l("Ionicons name, e.g. construct-outline, camera-outline, car-outline."),
                      "booking_fee_percent": _l("Leave empty to use the default rate from Commission settings.")}


@staff_required
def categories(request):
    qs = ServiceCategory.objects.annotate(
        n_workers=Count("workers", distinct=True), n_bookings=Count("bookings", distinct=True))
    return page(request, "categories.html", {"categories": qs})


@staff_required
def category_form(request, pk=None):
    instance = get_object_or_404(ServiceCategory, pk=pk) if pk else None
    form = CategoryForm(request.POST or None, request.FILES or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        category = form.save()
        messages.success(request, _("“%(name)s” saved.") % {"name": category.name})
        return redirect("console:categories")
    return page(request, "category_form.html", {"form": form, "instance": instance, "icon_choices": CATEGORY_ICONS})


# --------------------------------------------------------------------------- invitations (read-only)
@staff_required
def invitations(request):
    qs = AgencyInvitation.objects.select_related("agency", "worker__user").order_by("-created_at")
    return page(request, "invitations.html", {"page_obj": paginate(request, qs)})


# --------------------------------------------------------------------------- user create / edit
@staff_required
def user_create(request):
    form = UserCreateForm(request.POST or None, can_grant_superuser=request.user.is_superuser)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        messages.success(request, _("Account created for %(name)s.") % {"name": user.full_name})
        if user.is_worker:
            return redirect("console:worker", user.worker_profile.pk)
        if user.is_agency:
            return redirect("console:agency", user.owned_agency.pk)
        return redirect("console:users")
    return page(request, "user_form.html", {"form": form})


@staff_required
def user_edit(request, pk):
    target = get_object_or_404(User, pk=pk)
    if target.is_superuser and not request.user.is_superuser:
        messages.error(request, _("Only a full administrator can edit this account."))
        return redirect("console:users")
    form = UserEditForm(request.POST or None, instance=target)
    if target == request.user:
        form.fields["is_active"].disabled = True
        form.fields["is_staff"].disabled = True
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Changes saved for %(name)s.") % {"name": target.full_name})
        return redirect("console:users")
    return page(request, "user_edit.html", {"form": form, "target": target})


# --------------------------------------------------------------------------- my profile
@staff_required
def profile(request):
    user = request.user
    profile_form = ProfileForm(instance=user)
    password_form = PasswordChangeForm(user)
    if request.method == "POST" and request.POST.get("form") == "profile":
        profile_form = ProfileForm(request.POST, request.FILES, instance=user)
        if profile_form.is_valid():
            user = profile_form.save()
            messages.success(request, _("Your profile has been updated."))
            response = redirect("console:profile")
            if user.language in dict(settings.LANGUAGES):
                response.set_cookie(settings.LANGUAGE_COOKIE_NAME, user.language, max_age=31536000, samesite="Lax")
            return response
    elif request.method == "POST" and request.POST.get("form") == "password":
        password_form = PasswordChangeForm(user, request.POST)
        if password_form.is_valid():
            password_form.save()
            update_session_auth_hash(request, password_form.user)
            messages.success(request, _("Your password has been changed."))
            return redirect("console:profile")
    activity = {
        "verified_credentials": Credential.objects.filter(reviewed_by=user).count(),
        "member_since": user.date_joined,
        "last_login": user.last_login,
    }
    return page(request, "profile.html", {"profile_form": profile_form, "password_form": password_form,
                                          "activity": activity})


# --------------------------------------------------------------------------- language
def set_language(request):
    """Switch between English and Amharic for the website and the console."""
    lang = request.POST.get("language") or request.GET.get("lang")
    target = request.POST.get("next") or request.GET.get("next") or request.META.get("HTTP_REFERER") or "/"
    response = redirect(target)
    if lang in dict(settings.LANGUAGES):
        translation.activate(lang)
        response.set_cookie(settings.LANGUAGE_COOKIE_NAME, lang, max_age=31536000, samesite="Lax")
        if request.user.is_authenticated and request.user.language != lang:
            request.user.language = lang
            request.user.save(update_fields=["language"])
    return response
