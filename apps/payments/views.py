import json
import logging

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.bookings.models import Booking
from apps.memberships.models import Subscription

from . import chapa, services
from .models import Payment
from .serializers import CheckoutSerializer, PaymentSerializer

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
