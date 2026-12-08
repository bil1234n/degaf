from django.db.models import Q
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from . import services
from .models import Booking
from .serializers import (
    BalanceMethodSerializer,
    BookingCreateSerializer,
    BookingDetailSerializer,
    BookingSerializer,
    DisputeSerializer,
    LocationPingSerializer,
    PaymentSerializer,
    QuoteSerializer,
    TransitionSerializer,
)

S = Booking.Status


class BookingViewSet(mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin,
                     viewsets.GenericViewSet):
    """Bookings visible to the user: as customer, as worker, or as agency owner.

    Use `?as=customer|worker|agency` to choose a perspective and
    `?status=pending,accepted` (comma separated) or `?scope=active|history`.
    """

    permission_classes = (permissions.IsAuthenticated,)
    search_fields = ("reference", "title", "address")
    ordering_fields = ("created_at", "scheduled_date", "quoted_price")
    filterset_fields = ("payment_status", "category")

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Booking.objects.none()
        user = self.request.user
        qs = Booking.objects.select_related(
            "customer", "worker__user", "worker__primary_category", "worker__agency", "category", "agency", "review"
        )
        services.expire_unpaid()
        perspective = self.request.query_params.get("as")
        visibility = Q(customer=user) | Q(worker__user=user) | Q(agency__owner=user)
        if perspective == "customer":
            visibility = Q(customer=user)
        elif perspective == "worker":
            visibility = Q(worker__user=user)
        elif perspective == "agency":
            visibility = Q(agency__owner=user)
        qs = qs.filter(visibility)

        statuses = self.request.query_params.get("status")
        if statuses:
            qs = qs.filter(status__in=[s.strip() for s in statuses.split(",") if s.strip()])
        scope = self.request.query_params.get("scope")
        if scope == "active":
            qs = qs.filter(status__in=Booking.ACTIVE_STATUSES)
        elif scope == "history":
            qs = qs.filter(status__in=[S.COMPLETED, S.CANCELLED, S.DECLINED, S.DISPUTED])
        return qs

    def get_serializer_class(self):
        if self.action == "create":
            return BookingCreateSerializer
        if self.action == "retrieve":
            return BookingDetailSerializer
        return BookingSerializer

    @extend_schema(request=BookingCreateSerializer, responses={201: BookingDetailSerializer})
    def create(self, request, *args, **kwargs):
        serializer = BookingCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        worker = data.pop("worker")
        booking = services.create_booking(request.user, worker, **data)
        return Response(BookingDetailSerializer(booking, context={"request": request}).data,
                        status=status.HTTP_201_CREATED)

    def _detail(self, request, booking):
        booking = self.get_queryset().get(pk=booking.pk)
        return Response(BookingDetailSerializer(booking, context={"request": request}).data)

    def _transition(self, request, to_status):
        booking = self.get_object()
        serializer = TransitionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        location = None
        if data.get("latitude") is not None and data.get("longitude") is not None:
            location = {"latitude": data["latitude"], "longitude": data["longitude"], "accuracy": data.get("accuracy")}
        booking = services.transition(
            booking, request.user, to_status, note=data.get("note", ""), final_price=data.get("final_price"),
            location=location, reason=data.get("reason", ""),
        )
        if booking.fee_status == Booking.FeeStatus.REFUND_DUE:
            services.try_refund(booking, request.user)
        return self._detail(request, booking)

    @extend_schema(parameters=[QuoteSerializer], responses={200: dict})
    @action(detail=False, methods=["get"], permission_classes=[permissions.AllowAny])
    def quote(self, request):
        """Price summary before booking: job price, booking fee paid now, and the rest paid to the professional."""
        serializer = QuoteSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        return Response(services.quote(data["worker"], data.get("category"), data["units"]))

    @extend_schema(request=TransitionSerializer, responses={200: BookingDetailSerializer})
    @action(detail=True, methods=["post"], url_path="on-the-way")
    def on_the_way(self, request, pk=None):
        return self._transition(request, S.ON_THE_WAY)

    @extend_schema(request=TransitionSerializer, responses={200: BookingDetailSerializer})
    @action(detail=True, methods=["post"])
    def arrived(self, request, pk=None):
        return self._transition(request, S.ARRIVED)

    @extend_schema(request=LocationPingSerializer, responses={200: dict})
    @action(detail=True, methods=["post"])
    def location(self, request, pk=None):
        """The professional's phone shares its position while travelling to the job."""
        booking = self.get_object()
        serializer = LocationPingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        data["mode"] = data.get("mode") or None
        booking = services.record_location(booking, request.user, **data)
        return Response({"ok": True, "status": booking.status, "tracking": booking.is_tracking,
                         "trip_mode": services.trip_mode(booking)})

    @extend_schema(responses={200: dict})
    @action(detail=True, methods=["get"])
    def tracking(self, request, pk=None):
        """Live map data: the professional's position, road route, km and minutes left.

        Poll every few seconds. Pass `?have=<route_version>` and the route geometry is only sent when it changed.
        """
        booking = self.get_object()
        return Response(services.tracking_payload(booking, viewer=request.user,
                                                  have_version=request.query_params.get("have")))

    @extend_schema(request=BalanceMethodSerializer, responses={200: BookingDetailSerializer})
    @action(detail=True, methods=["post"], url_path="balance-method")
    def balance_method(self, request, pk=None):
        """The customer chooses how to pay the rest: cash to the professional, or Chapa."""
        booking = self.get_object()
        serializer = BalanceMethodSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.set_balance_method(booking, request.user, serializer.validated_data["method"])
        return self._detail(request, booking)

    @extend_schema(request=TransitionSerializer, responses={200: BookingDetailSerializer})
    @action(detail=True, methods=["post"])
    def accept(self, request, pk=None):
        return self._transition(request, S.ACCEPTED)

    @extend_schema(request=TransitionSerializer, responses={200: BookingDetailSerializer})
    @action(detail=True, methods=["post"])
    def decline(self, request, pk=None):
        return self._transition(request, S.DECLINED)

    @extend_schema(request=TransitionSerializer, responses={200: BookingDetailSerializer})
    @action(detail=True, methods=["post"])
    def start(self, request, pk=None):
        return self._transition(request, S.IN_PROGRESS)

    @extend_schema(request=TransitionSerializer, responses={200: BookingDetailSerializer})
    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        return self._transition(request, S.COMPLETED)

    @extend_schema(request=TransitionSerializer, responses={200: BookingDetailSerializer})
    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        return self._transition(request, S.CANCELLED)

    @extend_schema(request=DisputeSerializer, responses={200: BookingDetailSerializer})
    @action(detail=True, methods=["post"])
    def dispute(self, request, pk=None):
        """Report a problem. Both a reason (`reason`) and an explanation (`details`, 10+ characters) are required."""
        booking = self.get_object()
        serializer = DisputeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        booking = services.transition(booking, request.user, S.DISPUTED, note=data["details"], reason=data["reason"])
        return self._detail(request, booking)

    @extend_schema(request=PaymentSerializer, responses={200: BookingDetailSerializer})
    @action(detail=True, methods=["post"])
    def pay(self, request, pk=None):
        booking = self.get_object()
        serializer = PaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.mark_paid(booking, request.user, serializer.validated_data["payment_method"])
        return self._detail(request, booking)
