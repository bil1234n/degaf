"""Console management pages that replace the Django admin."""
from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.agencies.models import Agency
from apps.bookings import services as booking_services
from apps.bookings.models import Booking
from apps.core.storage import cloudinary_enabled
from apps.memberships.models import MembershipPlan
from apps.notifications.models import Notification
from apps.notifications.services import notify
from apps.payments import chapa
from apps.payments import services as payment_services
from apps.payments.models import Payment
from apps.workers.models import Credential, PortfolioItem, WorkerProfile
from apps.workers.services import refresh_agency_stats, refresh_verification, refresh_worker_stats

from apps.marketing.models import Banner

from . import search
from .forms_admin import (AgencyForm, BannerForm, BroadcastForm, CredentialForm, PlanForm, PortfolioForm, WorkerAccountForm,
                          WorkerProfileForm)
from .views_console import CATEGORY_ICONS, back, page, paginate, staff_required


def _error(request, exc):
    detail = getattr(exc, "detail", None) or str(exc)
    if isinstance(detail, list):
        detail = " ".join(str(d) for d in detail)
    messages.error(request, str(detail))


# --------------------------------------------------------------------------- map locations
def _pin(obj, user):
    """Data for a map pin: photo/logo, initials and colour."""
    if user is not None:  # professional
        photo = user.avatar.url if user.avatar else None
        name = user.full_name
        color = obj.primary_category.color if getattr(obj, "primary_category", None) else "#0F1D40"
        kind = "worker"
    else:  # agency
        photo = obj.logo.url if obj.logo else None
        name, color, kind = obj.name, "#DFA22D", "agency"
    initials = "".join(p[0] for p in name.split()[:2]).upper()
    return {"photo": photo, "initials": initials, "color": color, "kind": kind, "verified": bool(getattr(obj, "is_verified", False))}


def _location_context(obj, user):
    from apps.core.geo import SUB_CITY_CENTRES

    agency = getattr(obj, "agency", None) if user is not None else None
    return {
        "pin": _pin(obj, user),
        "presets": {k: list(v) for k, v in SUB_CITY_CENTRES.items()},
        "presets_names": list(SUB_CITY_CENTRES),
        "agency_point": [float(agency.latitude), float(agency.longitude)] if agency and agency.latitude is not None else None,
    }


# --------------------------------------------------------------------------- professional editor
@staff_required
def worker_edit(request, pk):
    worker = get_object_or_404(WorkerProfile.objects.select_related("user", "agency"), pk=pk)
    old_agency_id = worker.agency_id
    post = request.POST if request.method == "POST" and request.POST.get("form") == "profile" else None
    files = request.FILES if post else None
    account = WorkerAccountForm(post, files, instance=worker.user, prefix="u")
    profile = WorkerProfileForm(post, files, instance=worker, prefix="w")
    if post and account.is_valid() and profile.is_valid():
        with transaction.atomic():
            account.save()
            worker = profile.save(commit=False)
            if {"latitude", "longitude", "location_source"} & set(profile.changed_data):
                worker.location_updated_at = timezone.now()
            worker.save()
            profile.save_m2m()
            refresh_worker_stats(worker)
            for agency_id in {old_agency_id, worker.agency_id} - {None}:
                refresh_agency_stats(Agency.objects.get(pk=agency_id))
        messages.success(request, _("%(name)s's profile was saved.") % {"name": worker.user.full_name})
        return redirect("console:worker", pk=worker.pk)
    if post:
        messages.error(request, _("Please fix the highlighted fields."))
    return page(request, "worker_edit.html", {
        "w": worker, "account": account, "profile": profile, **_location_context(worker, worker.user),
        "credential_form": CredentialForm(prefix="c", initial={"status": Credential.Status.VERIFIED}),
        "portfolio_form": PortfolioForm(prefix="p"),
        "credentials": worker.credentials.all(), "portfolio": worker.portfolio.all(),
        "cloudinary": cloudinary_enabled(),
    })


@staff_required
@require_POST
def worker_credential_add(request, pk):
    worker = get_object_or_404(WorkerProfile, pk=pk)
    form = CredentialForm(request.POST, request.FILES, prefix="c")
    if form.is_valid():
        cred = form.save(commit=False)
        cred.worker = worker
        if cred.status != Credential.Status.PENDING:
            cred.reviewed_by, cred.reviewed_at = request.user, timezone.now()
        cred.save()
        refresh_verification(worker)
        messages.success(request, _("Document “%(title)s” added.") % {"title": cred.title})
    else:
        for field, errs in form.errors.items():
            label = form.fields[field].label if field in form.fields else ""
            messages.error(request, f"{label}: {' '.join(errs)}" if label else " ".join(errs))
    return redirect(f"/console/workers/{worker.pk}/edit/#documents")


@staff_required
@require_POST
def credential_delete(request, pk):
    cred = get_object_or_404(Credential, pk=pk)
    worker = cred.worker
    if cred.document:
        cred.document.delete(save=False)
    cred.delete()
    refresh_verification(worker)
    messages.success(request, _("Document removed."))
    return redirect(f"/console/workers/{worker.pk}/edit/#documents")


@staff_required
@require_POST
def worker_portfolio_add(request, pk):
    worker = get_object_or_404(WorkerProfile, pk=pk)
    form = PortfolioForm(request.POST, request.FILES, prefix="p")
    if form.is_valid():
        item = form.save(commit=False)
        item.worker = worker
        item.save()
        messages.success(request, _("Photo added to the portfolio."))
    else:
        for field, errs in form.errors.items():
            label = form.fields[field].label if field in form.fields else ""
            messages.error(request, f"{label}: {' '.join(errs)}" if label else " ".join(errs))
    return redirect(f"/console/workers/{worker.pk}/edit/#portfolio")


@staff_required
@require_POST
def portfolio_delete(request, pk):
    item = get_object_or_404(PortfolioItem, pk=pk)
    worker_pk = item.worker_id
    if item.image:
        item.image.delete(save=False)
    item.delete()
    messages.success(request, _("Photo removed."))
    return redirect(f"/console/workers/{worker_pk}/edit/#portfolio")


# --------------------------------------------------------------------------- agency editor
@staff_required
def agency_edit(request, pk):
    agency = get_object_or_404(Agency.objects.select_related("owner"), pk=pk)
    form = AgencyForm(request.POST or None, request.FILES or None, instance=agency)
    if request.method == "POST":
        if form.is_valid():
            agency = form.save(commit=False)
            if {"latitude", "longitude", "location_source"} & set(form.changed_data):
                agency.location_updated_at = timezone.now()
            if "verification_status" in form.changed_data and agency.verification_status == "verified":
                agency.verified_at = timezone.now()
            agency.save()
            messages.success(request, _("“%(name)s” saved.") % {"name": agency.name})
            return redirect("console:agency", pk=agency.pk)
        messages.error(request, _("Please fix the highlighted fields."))
    return page(request, "agency_edit.html", {"a": agency, "form": form, "cloudinary": cloudinary_enabled(),
                                              **_location_context(agency, None)})


# --------------------------------------------------------------------------- membership plans
@staff_required
def plan_form(request, pk=None):
    plan = get_object_or_404(MembershipPlan, pk=pk) if pk else None
    form = PlanForm(request.POST or None, instance=plan)
    if request.method == "POST":
        if form.is_valid():
            plan = form.save()
            messages.success(request, _("Plan “%(name)s” saved.") % {"name": plan.name})
            return redirect("console:memberships")
        messages.error(request, _("Please fix the highlighted fields."))
    return page(request, "plan_form.html", {"form": form, "plan": plan})


# --------------------------------------------------------------------------- disputes
@staff_required
@require_POST
def booking_resolve(request, pk, outcome):
    booking = get_object_or_404(Booking, pk=pk)
    try:
        booking_services.resolve_dispute(booking, request.user, outcome, note=request.POST.get("note", "").strip(),
                                         refund=request.POST.get("refund") == "on")
        messages.success(request, _("Dispute on %(ref)s resolved.") % {"ref": booking.reference})
    except Exception as exc:  # noqa: BLE001
        _error(request, exc)
    return redirect("console:booking", pk=pk)


# --------------------------------------------------------------------------- payments
@staff_required
def payments(request):
    qs = Payment.objects.select_related("user", "booking", "subscription__plan").order_by("-created_at")
    status = request.GET.get("status", "")
    purpose = request.GET.get("purpose", "")
    q = search.clean_query(request.GET.get("q"))
    if status:
        qs = qs.filter(status=status)
    if purpose:
        qs = qs.filter(purpose=purpose)
    qs = search.apply(qs, q, search.PAYMENT_FIELDS, search.PAYMENT_PHONES)
    ok = Payment.objects.filter(status=Payment.Status.SUCCESS)
    month_start = timezone.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    total = Payment.objects.count()
    kpis = {
        "collected": ok.aggregate(v=Sum("amount"))["v"] or 0,
        "month": ok.filter(paid_at__gte=month_start).aggregate(v=Sum("amount"))["v"] or 0,
        "fees": ok.aggregate(v=Sum("charge"))["v"] or 0,
        "pending": Payment.objects.filter(status=Payment.Status.PENDING).count(),
        "success_rate": round(ok.count() * 100 / total) if total else 0,
        "count": ok.count(),
    }
    tabs = [("", _("All"), total)] + [
        (value, label, Payment.objects.filter(status=value).count()) for value, label in Payment.Status.choices]
    by_method = ok.exclude(method="").values("method").annotate(n=Count("id"), v=Sum("amount")).order_by("-v")[:6]
    return page(request, "payments.html", {
        "page_obj": paginate(request, qs), "status": status, "purpose": purpose, "q": q, "tabs": tabs, "kpis": kpis,
        "by_method": by_method, "purposes": Payment.Purpose.choices, "configured": chapa.is_configured(),
    })


@staff_required
def payment_detail(request, tx_ref):
    p = get_object_or_404(Payment.objects.select_related("user", "booking", "subscription__plan"), tx_ref=tx_ref)
    return page(request, "payment_detail.html", {"p": p, "configured": chapa.is_configured()})


@staff_required
@require_POST
def payment_verify(request, tx_ref):
    p = get_object_or_404(Payment, tx_ref=tx_ref)
    try:
        p = payment_services.confirm(p)
        if p.status == Payment.Status.SUCCESS:
            messages.success(request, _("Chapa confirmed the payment."))
        else:
            messages.warning(request, _("Chapa reports this payment as: %(s)s") % {"s": p.get_status_display()})
    except chapa.ChapaError as exc:
        messages.error(request, str(exc))
    return back(request, "console:payments")


# --------------------------------------------------------------------------- manual payments
MP_TABS = (
    ("degaf", _("Waiting for Degaf")),
    ("professional", _("Waiting for professionals")),
    ("failed", _("Check failed")),
    ("confirmed", _("Confirmed")),
    ("rejected", _("Rejected")),
    ("all", _("All")),
)


def _mp_queryset(tab):
    from apps.payments.models import ManualPayment

    qs = ManualPayment.objects.select_related("payer", "payee", "booking", "subscription__plan", "receiver_confirmed_by")
    if tab == "degaf":
        return qs.filter(payee__isnull=True, status__in=ManualPayment.OPEN_STATUSES)
    if tab == "professional":
        return qs.filter(payee__isnull=False, status__in=ManualPayment.OPEN_STATUSES)
    if tab in ("failed", "confirmed", "rejected"):
        return qs.filter(status=tab)
    return qs


@staff_required
def manual_payments(request):
    """Transfers sent with a receipt: confirm the ones paid to Degaf, follow the ones paid to professionals."""
    from apps.payments import receipts
    from apps.payments.models import PaymentAccount

    from .forms_admin import PaymentAccountForm

    tab = request.GET.get("tab") or "degaf"
    q = search.clean_query(request.GET.get("q"))
    qs = _mp_queryset(tab)
    if q:
        qs = qs.filter(Q(reference__icontains=q) | Q(verified_reference__icontains=q) | Q(booking__reference__icontains=q)
                       | Q(payer__first_name__icontains=q) | Q(payer__last_name__icontains=q)
                       | Q(payer__phone__icontains=q.replace(" ", "")))
    tabs = [(key, label, _mp_queryset(key).count()) for key, label in MP_TABS]
    return page(request, "manual_payments.html", {
        "page_obj": paginate(request, qs), "tab": tab, "tabs": tabs, "q": q,
        "accounts": PaymentAccount.objects.filter(owner__isnull=True), "account_form": PaymentAccountForm(),
        "checker_ready": receipts.configured(),
        "checker_key": receipts.api_key()[:14],
        "enabled": booking_services.BookingSettings.load().allow_manual_payments,
    })


@staff_required
def manual_payment_detail(request, pk):
    from apps.payments import manual
    from apps.payments.models import ManualPayment

    mp = get_object_or_404(ManualPayment.objects.select_related("payer", "payee", "booking", "subscription__plan",
                                                                "account", "payment", "receiver_confirmed_by"), pk=pk)
    mp = manual.refresh(mp)
    others = ManualPayment.objects.filter(Q(booking=mp.booking) if mp.booking_id else Q(subscription=mp.subscription)) \
        .exclude(pk=mp.pk).order_by("-created_at")[:5]
    return page(request, "manual_payment_detail.html", {
        "mp": mp, "others": others, "lx": (mp.verification or {}).get("links_et") or {},
        "receipt": ((mp.verification or {}).get("links_et") or {}).get("receipt") or {},
    })


@staff_required
@require_POST
def manual_payments_test_links(request):
    """Ask links.et whether it accepts this server's key (no receipt is sent)."""
    from apps.payments import receipts

    ok, message = receipts.check_connection()
    (messages.success if ok else messages.error)(request, message)
    return redirect("console:manual-payments")


@staff_required
@require_POST
def manual_payment_action(request, pk, action):
    from apps.payments import manual
    from apps.payments.models import ManualPayment

    mp = get_object_or_404(ManualPayment, pk=pk)
    try:
        if action == "confirm":
            manual.confirm(mp, request.user)
            messages.success(request, _("Payment confirmed and applied."))
        elif action == "reject":
            manual.reject(mp, request.user, request.POST.get("reason", ""))
            messages.success(request, _("Payment rejected. The customer was told why."))
        elif action == "recheck":
            mp = manual.recheck(mp, request.user, site=request.build_absolute_uri("/").rstrip("/"))
            messages.info(request, _("Checked again: %(s)s") % {"s": mp.get_status_display()})
    except Exception as exc:  # noqa: BLE001
        _error(request, exc)
    return redirect("console:manual-payment", pk=pk)


@staff_required
@require_POST
def payment_account_save(request, pk=None):
    from apps.payments.models import PaymentAccount

    from .forms_admin import PaymentAccountForm

    instance = get_object_or_404(PaymentAccount, pk=pk, owner__isnull=True) if pk else None
    form = PaymentAccountForm(request.POST, instance=instance)
    if form.is_valid():
        account = form.save()
        messages.success(request, _("Saved %(a)s.") % {"a": account.label})
    else:
        for field, errors in form.errors.items():
            messages.error(request, f"{form.fields[field].label if field in form.fields else ''}: {' '.join(errors)}")
    return redirect(reverse("console:manual-payments") + "#accounts")


@staff_required
@require_POST
def payment_account_delete(request, pk):
    from apps.payments.models import PaymentAccount

    account = get_object_or_404(PaymentAccount, pk=pk, owner__isnull=True)
    if account.manual_payments.exists():
        account.is_active = False  # keep the history of payments made to it
        account.save(update_fields=["is_active", "updated_at"])
        messages.info(request, _("%(a)s is hidden from the app (payments were made to it).") % {"a": account.label})
    else:
        account.delete()
        messages.success(request, _("Account removed."))
    return redirect(reverse("console:manual-payments") + "#accounts")


# --------------------------------------------------------------------------- broadcast
def _audience(data):
    qs = User.objects.filter(is_active=True)
    a = data["audience"]
    if a == "verified":
        qs = qs.filter(worker_profile__verification_status=WorkerProfile.Verification.VERIFIED)
    elif a != "all":
        qs = qs.filter(role=a)
    if data.get("city"):
        qs = qs.filter(Q(city__iexact=data["city"]) | Q(worker_profile__city__iexact=data["city"]))
    return qs.distinct()


@staff_required
def broadcast(request):
    form = BroadcastForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        recipients = list(_audience(form.cleaned_data))
        for user in recipients:
            notify(user, form.cleaned_data["title"], form.cleaned_data["body"], kind="system",
                   data={"broadcast": True})
        messages.success(request, _("Message sent to %(n)s people.") % {"n": len(recipients)})
        return redirect("console:broadcast")
    recent = (Notification.objects.filter(data__broadcast=True).values("title", "body")
              .annotate(n=Count("id"), sent=Count("id", filter=Q(is_read=True))).order_by("-n")[:8])
    sizes = {key: _audience({"audience": key}).count() for key in ("all", "customer", "worker", "agency", "verified")}
    return page(request, "broadcast.html", {"form": form, "recent": recent, "sizes": sizes})


# --------------------------------------------------------------------------- settings
def _mask(value):
    if not value:
        return ""
    return value[:10] + "•" * 8 + value[-4:] if len(value) > 16 else "•" * len(value)


@staff_required
def system_settings(request):
    from apps.marketing.models import AppRelease

    from .forms_admin import AppReleaseForm

    release = AppRelease.objects.get_or_create(pk=1)[0]
    app_form = AppReleaseForm(request.POST or None, instance=release)
    if request.method == "POST" and app_form.is_valid():
        obj = app_form.save(commit=False)
        obj.updated_by = request.user
        obj.save()
        messages.success(request, _("App update settings saved. Phones see the change the next time the app opens."))
        return redirect(reverse("console:settings") + "#app-updates")
    c = settings.CHAPA
    cloud_name = ""
    if cloudinary_enabled():
        cloud_name = settings.CLOUDINARY_URL.rsplit("@", 1)[-1]
    return page(request, "settings.html", {
        "chapa": {"configured": chapa.is_configured(), "secret": _mask(c["SECRET_KEY"]),
                  "public": _mask(c["PUBLIC_KEY"]), "webhook": bool(c["WEBHOOK_SECRET"]),
                  "test_mode": "TEST" in (c["SECRET_KEY"] or "").upper()},
        "webhook_url": settings.SITE_URL + "/api/v1/payments/chapa/webhook/",
        "return_url": settings.SITE_URL + "/payments/return/<tx_ref>/",
        "cloudinary": {"enabled": cloudinary_enabled(), "cloud": cloud_name,
                       "folder": getattr(settings, "CLOUDINARY_FOLDER", "degaf")},
        "platform": settings.PLATFORM, "site_url": settings.SITE_URL, "debug": settings.DEBUG,
        "push": settings.EXPO_PUSH_ENABLED, "django_admin": settings.DJANGO_ADMIN_ENABLED,
        "plans": MembershipPlan.objects.filter(is_active=True).count(),
        "app_form": app_form, "release": release,
    })


# --------------------------------------------------------------------------- banners
@staff_required
def banners(request):
    items = list(Banner.objects.all())
    return page(request, "banners.html", {"banners": items, "live": sum(1 for b in items if b.is_live)})


@staff_required
def banner_form(request, pk=None):
    banner = get_object_or_404(Banner, pk=pk) if pk else None
    form = BannerForm(request.POST or None, request.FILES or None, instance=banner)
    if request.method == "POST":
        if form.is_valid():
            banner = form.save()
            messages.success(request, _("Banner “%(t)s” saved.") % {"t": banner.title})
            return redirect("console:banners")
        messages.error(request, _("Please fix the highlighted fields."))
    return page(request, "banner_form.html", {"form": form, "banner": banner,
                                              "icon_choices": CATEGORY_ICONS})


@staff_required
@require_POST
def banner_action(request, pk, action):
    banner = get_object_or_404(Banner, pk=pk)
    if action == "toggle":
        banner.is_active = not banner.is_active
        banner.save(update_fields=["is_active"])
        messages.success(request, _("Banner shown in the app.") if banner.is_active else _("Banner hidden."))
    elif action == "delete":
        if banner.image:
            banner.image.delete(save=False)
        banner.delete()
        messages.success(request, _("Banner deleted."))
    return redirect("console:banners")


# --------------------------------------------------------------------------- live map
@staff_required
def live_map(request):
    from apps.core.geo import Source
    from apps.workers.models import ServiceCategory

    labels = dict(Source.CHOICES)
    points = []
    workers = WorkerProfile.objects.filter(latitude__isnull=False, is_active=True).select_related("user", "primary_category")
    for w in workers:
        pin = _pin(w, w.user)
        points.append({**pin, "lat": float(w.latitude), "lng": float(w.longitude), "name": w.user.full_name,
                       "short": w.user.first_name, "sub": f"{w.primary_category.name if w.primary_category else ''} · {w.sub_city or w.city}",
                       "rating": f"{w.average_rating}", "extra": f"{w.rate:,.0f} ETB / {w.get_price_unit_display()}",
                       "category": w.primary_category.slug if w.primary_category else "",
                       "source": w.location_source, "sourceLabel": str(labels.get(w.location_source, "")),
                       "url": f"/console/workers/{w.pk}/"})
    agencies = Agency.objects.filter(latitude__isnull=False, is_active=True).prefetch_related("workers__primary_category")
    for a in agencies:
        pin = _pin(a, None)
        team = [x for x in a.workers.all() if x.is_active]
        points.append({**pin, "lat": float(a.latitude), "lng": float(a.longitude), "name": a.name, "short": a.name[:18],
                       "sub": f"{a.get_agency_type_display()} · {a.sub_city or a.city}", "rating": f"{a.average_rating}",
                       "extra": f"{len(team)} pros", "categories": sorted({x.primary_category.slug for x in team if x.primary_category}),
                       "source": a.location_source, "sourceLabel": str(labels.get(a.location_source, "")),
                       "url": f"/console/agencies/{a.pk}/"})
    return page(request, "live_map.html", {
        "points": points, "categories": ServiceCategory.objects.filter(is_active=True),
        "n_workers": len(workers), "n_agencies": len(agencies),
    })



# --------------------------------------------------------------------------- commission (booking fee)
@staff_required
def commission(request):
    from apps.bookings.models import BookingSettings
    from apps.workers.models import ServiceCategory

    from .forms_admin import CommissionForm

    cfg = BookingSettings.load()
    form = CommissionForm(request.POST or None, instance=cfg)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.updated_by = request.user
        obj.save()
        messages.success(request, _("Commission settings saved. New bookings use them right away."))
        return redirect("console:commission")
    paid = Booking.objects.filter(fee_status=Booking.FeeStatus.PAID)
    month_start = timezone.localdate().replace(day=1)
    stats = {
        "fees_total": paid.aggregate(v=Sum("commission_amount"))["v"] or 0,
        "fees_month": paid.filter(fee_paid_at__date__gte=month_start).aggregate(v=Sum("commission_amount"))["v"] or 0,
        "paid_bookings": paid.count(),
        "refunds_due": Booking.objects.filter(fee_status=Booking.FeeStatus.REFUND_DUE).count(),
        "refunded": Booking.objects.filter(fee_status=Booking.FeeStatus.REFUNDED).aggregate(
            v=Sum("commission_amount"))["v"] or 0,
        "payouts_due": Booking.objects.filter(payout_status=Booking.PayoutStatus.DUE).count(),
        "awaiting": Booking.objects.filter(status=Booking.Status.AWAITING_PAYMENT).count(),
    }
    return page(request, "commission.html", {
        "form": form, "cfg": cfg, "stats": stats,
        "overrides": ServiceCategory.objects.filter(booking_fee_percent__isnull=False).order_by("name"),
        "chapa_ready": chapa.is_configured(),
    })
