import hmac
import json
import logging

from django.conf import settings
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.utils.translation import gettext
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, permissions, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from apps.bookings.models import Booking
from apps.memberships.models import Subscription

from . import chapa, manual, receipts, services
from .models import ManualPayment, Payment, PaymentAccount
from .serializers import (CheckoutSerializer, ManualOptionsSerializer, ManualPaymentSerializer,
                          ManualPaymentSubmitSerializer, PaymentAccountSerializer, PaymentSerializer)

logger = logging.getLogger(__name__)


class PaymentViewSet(viewsets.ReadOnlyModelViewSet):
    """Online payments with Chapa (telebirr, CBE Birr, M-Pesa, cards…).

    1. POST /payments/booking/{id}/checkout/ or /payments/subscription/{id}/checkout/
       returns a `checkout_url`. Open it in a browser.
    2. After paying, Chapa redirects back and notifies our webhook.
    3. POST /payments/{tx_ref}/verify/ to refresh the status at any time.
    """

    serializer_class = PaymentSerializer
    permission_classes = (permissions.IsAuthenticated,)
    lookup_field = "tx_ref"
    filterset_fields = ("status", "purpose")

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Payment.objects.none()
        return Payment.objects.filter(user=self.request.user).select_related("booking", "subscription__plan")

    @extend_schema(request=CheckoutSerializer, responses={201: PaymentSerializer})
    @action(detail=False, methods=["post"], url_path=r"booking/(?P<booking_id>\d+)/fee-checkout")
    def booking_fee_checkout(self, request, booking_id=None):
        """Pay the booking fee to confirm a booking."""
        booking = get_object_or_404(Booking, pk=booking_id)
        payment = services.checkout_booking_fee(booking, request.user, app=request.data.get("from_app", True),
                                                request=request)
        return Response(PaymentSerializer(payment).data, status=201)

    @extend_schema(request=CheckoutSerializer, responses={201: PaymentSerializer})
    @action(detail=False, methods=["post"], url_path=r"booking/(?P<booking_id>\d+)/checkout")
    def booking_checkout(self, request, booking_id=None):
        """Pay the rest of the job price online after the job is done."""
        booking = get_object_or_404(Booking, pk=booking_id)
        payment = services.checkout_booking(booking, request.user, app=request.data.get("from_app", True),
                                            request=request)
        return Response(PaymentSerializer(payment).data, status=201)

    @extend_schema(responses={200: dict})
    @action(detail=False, methods=["get"])
    def banks(self, request):
        """Banks and wallets for payout accounts (from Chapa, cached for 12 hours)."""
        from django.core.cache import cache

        rows = cache.get("chapa:banks")
        if rows is None:
            rows = chapa.banks()
            if rows:
                cache.set("chapa:banks", rows, 12 * 3600)
        return Response({"banks": rows, "chapa_configured": chapa.is_configured()})

    @extend_schema(request=CheckoutSerializer, responses={201: PaymentSerializer})
    @action(detail=False, methods=["post"], url_path=r"subscription/(?P<subscription_id>\d+)/checkout")
    def subscription_checkout(self, request, subscription_id=None):
        sub = get_object_or_404(Subscription, pk=subscription_id)
        payment = services.checkout_subscription(sub, request.user, app=request.data.get("from_app", True),
                                                 request=request)
        return Response(PaymentSerializer(payment).data, status=201)

    @extend_schema(request=None, responses={200: PaymentSerializer})
    @action(detail=True, methods=["post"])
    def verify(self, request, tx_ref=None):
        payment = self.get_object()
        try:
            payment = services.confirm(payment)
        except chapa.ChapaError as exc:
            return Response({"detail": str(exc)}, status=502)
        return Response(PaymentSerializer(payment).data)


@csrf_exempt
@require_POST
def chapa_webhook(request):
    """Chapa calls this after every payment. We trust only a valid signature + our own verify call."""
    if not chapa.valid_webhook(request.body, request.headers):
        logger.warning("Rejected Chapa webhook with an invalid signature")
        return HttpResponse(status=401)
    try:
        event = json.loads(request.body or b"{}")
    except ValueError:
        return HttpResponse(status=400)
    tx_ref = event.get("tx_ref") or (event.get("data") or {}).get("tx_ref")
    payment = Payment.objects.filter(tx_ref=tx_ref).first()
    if payment:
        try:
            services.confirm(payment)
        except chapa.ChapaError:
            logger.exception("Webhook verify failed for %s", tx_ref)
            return HttpResponse(status=502)
    return HttpResponse(status=200)


@csrf_exempt
@require_POST
def links_et_webhook(request):
    """links.et sends a receipt check's result here – also when our own call stopped waiting for it.

    The address carries the payment and a token only we can make; the body must carry links.et's signature."""
    mp_id, token = request.GET.get("mp", ""), request.GET.get("token", "")
    if not (mp_id.isdigit() and hmac.compare_digest(token.encode(), manual.webhook_token(int(mp_id)).encode())):
        return HttpResponse(status=404)
    if not receipts.valid_webhook(request.body, request.headers.get("Links-Signature", "")):
        logger.warning("Rejected links.et webhook with an invalid signature (payment %s)", mp_id)
        return HttpResponse(status=401)
    try:
        event = json.loads(request.body or b"{}")
    except ValueError:
        return HttpResponse(status=400)
    if isinstance(event, dict):
        manual.apply_webhook(int(mp_id), event)
    return HttpResponse(status=200)


def payment_return(request, tx_ref):
    """Page the customer lands on after the Chapa checkout."""
    payment = get_object_or_404(Payment.objects.select_related("booking", "subscription__plan", "user"), tx_ref=tx_ref)
    error = None
    if payment.status == Payment.Status.PENDING:
        try:
            payment = services.confirm(payment)
        except chapa.ChapaError as exc:
            error = str(exc)
    app_link = f"{settings.APP_RETURN_URL}?tx_ref={payment.tx_ref}&status={payment.status}"
    return render(request, "web/payment_return.html", {
        "payment": payment, "error": error, "app_link": app_link, "from_app": request.GET.get("app") == "1",
    })


@csrf_exempt  # DEBUG-only test page; no real money moves
def payment_test_checkout(request, tx_ref):
    """Local test checkout (DEBUG servers without Chapa keys). Never available in production."""
    from django.http import Http404
    from django.shortcuts import redirect

    payment = get_object_or_404(Payment.objects.select_related("booking", "subscription__plan"), tx_ref=tx_ref)
    if not services.test_mode() or payment.provider != "test":
        raise Http404
    app = request.GET.get("app") == "1"
    if request.method == "POST":
        services.complete_test_payment(payment, paid=request.POST.get("action") == "pay")
        return redirect(reverse("payment-return", args=[tx_ref]) + ("?app=1" if app else ""))
    return render(request, "web/payment_test_checkout.html", {"payment": payment, "app": app})


# --------------------------------------------------------------------------- manual payments
def _manual_target(request, data):
    booking = subscription = None
    if data.get("booking"):
        booking = get_object_or_404(Booking.objects.select_related("customer", "worker__user", "agency"),
                                    pk=data["booking"])
    if data.get("subscription"):
        subscription = get_object_or_404(Subscription, pk=data["subscription"])
    return booking, subscription


class ManualPaymentViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Pay outside the app (bank transfer, telebirr…) and send the proof.

    GET  /manual-payments/options/?purpose=booking_fee&booking=12   accounts to pay to, amount, open payment
    POST /manual-payments/   (multipart) purpose, booking|subscription, account, proof (reference, link or SMS),
         receipt_url, file (screenshot or PDF), note  → checked with the bank right away
    GET  /manual-payments/?booking=12   payments of a booking (as payer or receiver)
    POST /manual-payments/{id}/confirm/   the receiver: "I received it"  (Degaf staff for booking fees)
    POST /manual-payments/{id}/reject/    the receiver: "Not received" + reason
    POST /manual-payments/{id}/recheck/   while "Pending": ask for the bank's answer (staff: check again)

    A customer may send proof at most MANUAL_PAYMENT_MAX_TRIES times (2) per payment; then only Chapa.
    """

    serializer_class = ManualPaymentSerializer
    permission_classes = (permissions.IsAuthenticated,)
    filterset_fields = ("booking", "subscription", "status", "purpose")
    throttle_scope = "manual_payment"

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return ManualPayment.objects.none()
        qs = ManualPayment.objects.select_related("payer", "payee", "booking", "subscription__plan")
        user = self.request.user
        return qs if user.is_staff else qs.filter(Q(payer=user) | Q(payee=user))

    def get_throttles(self):
        # Sending proof and asking the bank again each cost a bank check: 12 an hour per person.
        return [ScopedRateThrottle()] if self.action in ("create", "recheck") else super().get_throttles()

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        for mp in qs.filter(status=ManualPayment.Status.CHECKING)[:3]:
            manual.refresh(mp, slow=False)  # the bank was still busy: ask again (quick questions only)
        return super().list(request, *args, **kwargs)

    def retrieve(self, request, *args, **kwargs):
        mp = manual.refresh(self.get_object())
        return Response(self.get_serializer(mp).data)

    @extend_schema(request=ManualPaymentSubmitSerializer, responses={201: ManualPaymentSerializer})
    def create(self, request):
        ser = ManualPaymentSubmitSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        booking, subscription = _manual_target(request, data)
        mp = manual.submit(request.user, data["purpose"], data["account"], proof_text=data.get("proof", ""),
                           receipt_url=data.get("receipt_url", ""), file=data.get("file"), note=data.get("note", ""),
                           booking=booking, subscription=subscription, site=services.public_url(request))
        return Response(self.get_serializer(mp).data, status=201)

    @extend_schema(responses={200: ManualOptionsSerializer})
    @action(detail=False, methods=["get"])
    def options(self, request):
        purpose = request.query_params.get("purpose", "")
        if purpose not in Payment.Purpose.values:
            raise ValidationError({"purpose": gettext("Unknown payment.")})
        booking, subscription = _manual_target(request, request.query_params)
        data = manual.options(request.user, purpose, booking, subscription)
        return Response(ManualOptionsSerializer(data, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def confirm(self, request, pk=None):
        mp = manual.confirm(self.get_object(), request.user)
        mp.refresh_from_db()
        return Response(self.get_serializer(mp).data)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        mp = manual.reject(self.get_object(), request.user, request.data.get("reason", ""))
        return Response(self.get_serializer(mp).data)

    @action(detail=True, methods=["post"])
    def recheck(self, request, pk=None):
        mp = manual.recheck(self.get_object(), request.user, site=services.public_url(request))
        return Response(self.get_serializer(mp).data)


class PaymentAccountViewSet(viewsets.ModelViewSet):
    """Where customers can pay you by transfer (professionals and agency owners): bank accounts and wallets."""

    serializer_class = PaymentAccountSerializer
    permission_classes = (permissions.IsAuthenticated,)
    pagination_class = None

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return PaymentAccount.objects.none()
        return PaymentAccount.objects.filter(owner=self.request.user)

    def perform_create(self, serializer):
        user = self.request.user
        if user.role not in (user.Role.WORKER, user.Role.AGENCY):
            raise PermissionDenied(gettext("Only professionals and agencies receive payments."))
        if PaymentAccount.objects.filter(owner=user).count() >= 8:
            raise ValidationError(gettext("You can add up to 8 accounts."))
        serializer.save(owner=user)
