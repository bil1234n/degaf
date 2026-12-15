from django.db.models import Count, F, Min, Q
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, parsers, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apps.core.locations import apply_location
from apps.core.permissions import IsWorker
from apps.payments.payouts import PayoutSerializer, payout_data, save_payout
from apps.core.serializers_location import SetLocationSerializer

from .filters import WorkerFilter
from .models import Credential, FavoriteWorker, PortfolioItem, ServiceCategory, WorkerProfile
from .serializers import (
    CredentialSerializer,
    FavoriteSerializer,
    PortfolioItemSerializer,
    ServiceCategorySerializer,
    WorkerDetailSerializer,
    WorkerListSerializer,
    WorkerProfileUpdateSerializer,
)
from .services import refresh_worker_stats, touch_presence


class ServiceCategoryViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ServiceCategorySerializer
    permission_classes = (permissions.AllowAny,)
    pagination_class = None
    lookup_field = "slug"
    search_fields = ("name", "name_am", "name_om", "name_ar", "description")

    def get_queryset(self):
        live = Q(workers__is_active=True, workers__user__is_active=True)
        return ServiceCategory.objects.filter(is_active=True).annotate(
            worker_count=Count("workers", filter=live, distinct=True),
            starting_price=Min("workers__rate", filter=live & Q(workers__rate__gt=0)),
        )


from apps.core.geo import request_point as _point, with_distance  # noqa: E402


class WorkerViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Browse, search and filter professionals."""

    permission_classes = (permissions.IsAuthenticatedOrReadOnly,)
    filterset_class = WorkerFilter
    search_fields = ("user__first_name", "user__last_name", "headline", "bio", "categories__name", "categories__name_am",
                     "categories__name_om", "categories__name_ar", "skills")
    ordering_fields = ("rank_score", "average_rating", "rate", "completed_jobs", "years_of_experience",
                       "success_rate", "created_at", "distance_km")
    ordering = ("-is_featured", "-rank_score")

    def get_queryset(self):
        """Pass ?lat=&lng= to get distance_km; add &radius_km= to only keep professionals within reach."""
        lat, lng = _point(self.request)
        qs = with_distance(WorkerProfile.objects.public().distinct(), lat, lng)
        radius = self.request.query_params.get("radius_km")
        if lat is not None and radius:
            try:
                qs = qs.filter(latitude__isnull=False, distance_km__lte=float(radius))
            except ValueError:
                pass
        return qs

    @action(detail=False, methods=["get"])
    def map(self, request):
        """Markers for the NearBy map: every matching professional with a location (max 300)."""
        qs = self.filter_queryset(self.get_queryset()).filter(latitude__isnull=False, longitude__isnull=False)
        lat, _ = _point(request)
        qs = qs.order_by("distance_km") if lat is not None else qs.order_by("-rank_score")
        return Response(WorkerListSerializer(qs[:300], many=True, context={"request": request}).data)

    def get_serializer_class(self):
        return WorkerDetailSerializer if self.action == "retrieve" else WorkerListSerializer

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        if not request.user.is_authenticated or request.user != instance.user:
            WorkerProfile.objects.filter(pk=instance.pk).update(profile_views=F("profile_views") + 1)
        return Response(self.get_serializer(instance).data)

    @action(detail=False, methods=["get"])
    def featured(self, request):
        qs = self.get_queryset().filter(is_available=True).order_by("-is_featured", "-rank_score")[:10]
        return Response(WorkerListSerializer(qs, many=True, context={"request": request}).data)

    @action(detail=True, methods=["post", "delete"], permission_classes=[permissions.IsAuthenticated])
    def favorite(self, request, pk=None):
        worker = self.get_object()
        if request.method == "DELETE":
            FavoriteWorker.objects.filter(customer=request.user, worker=worker).delete()
            return Response({"is_favorite": False})
        FavoriteWorker.objects.get_or_create(customer=request.user, worker=worker)
        return Response({"is_favorite": True}, status=status.HTTP_201_CREATED)

    # ----- the logged-in worker's own profile ---------------------------
    @extend_schema(request=WorkerProfileUpdateSerializer, responses={200: WorkerDetailSerializer})
    @action(detail=False, methods=["get", "patch"], permission_classes=[IsWorker],
            parser_classes=[parsers.JSONParser, parsers.MultiPartParser, parsers.FormParser])
    def me(self, request):
        profile = request.user.worker_profile
        touch_presence(profile)
        if request.method == "PATCH":
            serializer = WorkerProfileUpdateSerializer(profile, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            refresh_worker_stats(profile)
        profile = WorkerProfile.objects.public().get(pk=profile.pk)
        return Response(WorkerDetailSerializer(profile, context={"request": request}).data)

    @extend_schema(request=SetLocationSerializer, responses={200: WorkerDetailSerializer})
    @action(detail=False, methods=["post"], url_path="me/location", permission_classes=[IsWorker])
    def set_location(self, request):
        """Set the work location: {source: gps|map|agency|area, latitude?, longitude?}."""
        data = SetLocationSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        profile = WorkerProfile.objects.select_related("agency").get(user=request.user)
        apply_location(profile, data.validated_data["source"], data.validated_data.get("latitude"),
                       data.validated_data.get("longitude"))
        profile = WorkerProfile.objects.public().get(pk=profile.pk)
        return Response(WorkerDetailSerializer(profile, context={"request": request}).data)

    @extend_schema(request=None, responses={200: dict})
    @action(detail=False, methods=["post"], url_path="me/heartbeat", permission_classes=[IsWorker])
    def heartbeat(self, request):
        """Called by the professional's app while it is open: shows them as "Online now"."""
        profile = touch_presence(request.user.worker_profile)
        return Response({"ok": True, "last_seen_at": profile.last_seen_at})

    @extend_schema(request=PayoutSerializer, responses={200: dict})
    @action(detail=False, methods=["get", "put"], url_path="me/payout", permission_classes=[IsWorker])
    def payout(self, request):
        """Bank or wallet account that receives job payments made online (Chapa split payments)."""
        profile = request.user.worker_profile
        if request.method == "PUT":
            serializer = PayoutSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            save_payout(profile, serializer.validated_data, business_name=profile.user.full_name)
        return Response(payout_data(profile))

    @action(detail=False, methods=["get"], url_path="me/dashboard", permission_classes=[IsWorker])
    def dashboard(self, request):
        from django.db.models import Sum

        from apps.bookings.models import Booking
        from apps.memberships.models import active_plan_for
        from apps.memberships.serializers import MembershipPlanSerializer

        profile = request.user.worker_profile
        bookings = Booking.objects.filter(worker=profile)
        S = Booking.Status
        plan = active_plan_for(request.user)
        return Response(
            {
                "pending_requests": bookings.filter(status=S.PENDING).count(),
                "active_jobs": bookings.filter(status__in=[S.ACCEPTED, S.IN_PROGRESS]).count(),
                "completed_jobs": profile.completed_jobs,
                "earnings": bookings.filter(status=S.COMPLETED).aggregate(v=Sum("worker_earning"))["v"] or 0,
                "average_rating": profile.average_rating,
                "total_reviews": profile.total_reviews,
                "success_rate": profile.success_rate,
                "profile_views": profile.profile_views,
                "level": profile.level,
                "verification_status": profile.verification_status,
                "membership": MembershipPlanSerializer(plan).data if plan else None,
            }
        )


class OwnWorkerObjectsMixin:
    permission_classes = (IsWorker,)
    parser_classes = (parsers.MultiPartParser, parsers.FormParser, parsers.JSONParser)

    def worker(self):
        profile = getattr(self.request.user, "worker_profile", None)
        if not profile:
            raise PermissionDenied(gettext("Worker profile not found."))
        return profile

    def perform_create(self, serializer):
        serializer.save(worker=self.worker())


class CredentialViewSet(OwnWorkerObjectsMixin, viewsets.ModelViewSet):
    """A worker manages their degrees, certificates and licenses."""

    serializer_class = CredentialSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Credential.objects.none()
        return Credential.objects.filter(worker__user=self.request.user)

    def perform_create(self, serializer):
        worker = self.worker()
        serializer.save(worker=worker)
        if worker.verification_status == WorkerProfile.Verification.UNVERIFIED:
            worker.verification_status = WorkerProfile.Verification.PENDING
            worker.save(update_fields=["verification_status"])

    def perform_update(self, serializer):
        # Editing a credential sends it back for review.
        serializer.save(status=Credential.Status.PENDING)


class PortfolioViewSet(OwnWorkerObjectsMixin, viewsets.ModelViewSet):
    serializer_class = PortfolioItemSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return PortfolioItem.objects.none()
        return PortfolioItem.objects.filter(worker__user=self.request.user)


class FavoriteViewSet(mixins.ListModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet):
    serializer_class = FavoriteSerializer
    permission_classes = (permissions.IsAuthenticated,)

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return FavoriteWorker.objects.none()
        return FavoriteWorker.objects.filter(customer=self.request.user).select_related(
            "worker__user", "worker__primary_category", "worker__agency"
        )


class NearbyView(viewsets.ViewSet):
    """Professionals and agencies around a point, for the NearBy map.

    GET /nearby/?lat=&lng=&radius_km=10&kind=all|workers|agencies&category=&search=&verified=&min_rating=
    """

    permission_classes = (permissions.AllowAny,)

    @extend_schema(responses={200: None})
    def list(self, request):
        from apps.agencies.models import Agency
        from apps.agencies.serializers import AgencyMapSerializer

        lat, lng = _point(request)
        kind = request.query_params.get("kind", "all")
        try:
            radius = min(float(request.query_params.get("radius_km", 15)), 200)
        except ValueError:
            radius = 15
        out = {"workers": [], "agencies": [], "center": {"latitude": lat, "longitude": lng}, "radius_km": radius}

        if kind in ("all", "workers"):
            qs = WorkerFilter(request.query_params, queryset=with_distance(
                WorkerProfile.objects.public().filter(latitude__isnull=False).distinct(), lat, lng), request=request).qs
            if lat is not None:
                qs = qs.filter(distance_km__lte=radius).order_by("distance_km")
            else:
                qs = qs.order_by("-rank_score")
            out["workers"] = WorkerListSerializer(qs[:200], many=True, context={"request": request}).data

        if kind in ("all", "agencies"):
            aqs = Agency.objects.filter(is_active=True, latitude__isnull=False).annotate(
                worker_count=Count("workers", filter=Q(workers__is_active=True), distinct=True))
            category = request.query_params.get("category")
            if category:
                aqs = aqs.filter(workers__primary_category__slug=category, workers__is_active=True).distinct()
            search = request.query_params.get("search")
            if search:
                aqs = aqs.filter(Q(name__icontains=search) | Q(description__icontains=search))
            if request.query_params.get("verified") in ("true", "1"):
                aqs = aqs.filter(verification_status="verified")
            aqs = with_distance(aqs, lat, lng)
            if lat is not None:
                aqs = aqs.filter(distance_km__lte=radius).order_by("distance_km")
            else:
                aqs = aqs.order_by("-average_rating")
            out["agencies"] = AgencyMapSerializer(aqs[:100], many=True, context={"request": request}).data
        return Response(out)
