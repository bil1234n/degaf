from django.shortcuts import get_object_or_404
from django.utils.translation import gettext
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.notifications.services import notify

from .models import MembershipPlan, Subscription, active_plan_for
from .serializers import (
    ConfirmPaymentSerializer,
    MembershipPlanSerializer,
    SubscribeSerializer,
    SubscriptionSerializer,
)


class MembershipPlanViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = MembershipPlanSerializer
    permission_classes = (permissions.AllowAny,)
    filterset_fields = ("audience", "tier")
    pagination_class = None

    def get_queryset(self):
        return MembershipPlan.objects.filter(is_active=True)


class SubscriptionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = SubscriptionSerializer
    permission_classes = (permissions.IsAuthenticated,)

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Subscription.objects.none()
        return Subscription.objects.filter(user=self.request.user).select_related("plan")

    @action(detail=False, methods=["get"])
    def current(self, request):
        plan = active_plan_for(request.user)
        sub = self.get_queryset().filter(status=Subscription.Status.ACTIVE).first()
        return Response(
            {
                "plan": MembershipPlanSerializer(plan).data if plan else None,
                "subscription": SubscriptionSerializer(sub).data if sub else None,
            }
        )

    @extend_schema(request=SubscribeSerializer, responses={201: SubscriptionSerializer})
    @action(detail=False, methods=["post"])
    def subscribe(self, request):
        serializer = SubscribeSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        plan = serializer.validated_data["plan"]
        cycle = serializer.validated_data["billing_cycle"]
        amount = plan.price_yearly if cycle == Subscription.Cycle.YEARLY else plan.price_monthly
        sub = Subscription.objects.create(
            user=request.user, plan=plan, billing_cycle=cycle, amount=amount,
            payment_method=serializer.validated_data["payment_method"],
        )
        if plan.is_free:
            sub.activate()
        return Response(SubscriptionSerializer(sub).data, status=status.HTTP_201_CREATED)

    @extend_schema(request=ConfirmPaymentSerializer, responses={200: SubscriptionSerializer})
    @action(detail=False, methods=["post"], url_path="confirm-payment")
    def confirm_payment(self, request):
        """Check a membership payment with Chapa and activate the plan when it is paid.

        Normal flow: POST /payments/subscription/{id}/checkout/ → pay on Chapa →
        the webhook activates the plan. This endpoint lets the app re-check.
        """
        from apps.payments import chapa
        from apps.payments import services as payment_services

        serializer = ConfirmPaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        sub = get_object_or_404(self.get_queryset(), payment_reference=serializer.validated_data["payment_reference"])
        if sub.status == Subscription.Status.PENDING_PAYMENT:
            payment = sub.payments.order_by("-created_at").first()
            if not payment:
                return Response({"detail": gettext("No payment has been started for this membership.")},
                                status=status.HTTP_400_BAD_REQUEST)
            try:
                payment_services.confirm(payment)
            except chapa.ChapaError as exc:
                return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
            sub.refresh_from_db()
        if sub.status != Subscription.Status.ACTIVE:
            return Response({"detail": gettext("Payment not completed yet.")}, status=status.HTTP_400_BAD_REQUEST)
        return Response(SubscriptionSerializer(sub).data)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        sub = self.get_object()
        if sub.status not in (Subscription.Status.ACTIVE, Subscription.Status.PENDING_PAYMENT):
            return Response({"detail": gettext("This subscription cannot be cancelled.")}, status=status.HTTP_400_BAD_REQUEST)
        sub.status = Subscription.Status.CANCELLED
        sub.auto_renew = False
        sub.save(update_fields=["status", "auto_renew", "updated_at"])
        return Response(SubscriptionSerializer(sub).data)
