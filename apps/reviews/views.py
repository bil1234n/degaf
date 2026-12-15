from django.db.models import Avg, Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.translation import gettext
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from apps.notifications.services import notify
from apps.workers.models import WorkerProfile

from .models import Review
from .serializers import RatingSummarySerializer, ReplySerializer, ReviewSerializer


class ReviewViewSet(mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin,
                    viewsets.GenericViewSet):
    """Public reviews. Filter with `?worker=<id>` or `?agency=<id>`."""

    serializer_class = ReviewSerializer
    permission_classes = (permissions.IsAuthenticatedOrReadOnly,)
    filterset_fields = ("worker", "rating")
    ordering_fields = ("created_at", "rating")

    def get_queryset(self):
        qs = Review.objects.filter(is_visible=True).select_related("reviewer", "booking__category")
        agency = self.request.query_params.get("agency")
        if agency:
            qs = qs.filter(booking__agency_id=agency)
        return qs

    def perform_create(self, serializer):
        review = serializer.save()
        notify(review.worker.user, "New review", "You received a %(n)s★ review.",
               kind="review", data={"review_id": review.id, "booking_id": review.booking_id},
               params={"n": review.rating})

    @extend_schema(request=ReplySerializer, responses={200: ReviewSerializer})
    @action(detail=True, methods=["post"], permission_classes=[permissions.IsAuthenticated])
    def reply(self, request, pk=None):
        review = self.get_object()
        if review.worker.user_id != request.user.id:
            raise PermissionDenied(gettext("Only the reviewed professional can reply."))
        serializer = ReplySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        review.worker_reply = serializer.validated_data["reply"]
        review.replied_at = timezone.now()
        review.save(update_fields=["worker_reply", "replied_at", "updated_at"])
        return Response(ReviewSerializer(review, context={"request": request}).data)

    @extend_schema(parameters=[OpenApiParameter("worker", int, required=True)],
                   responses={200: RatingSummarySerializer})
    @action(detail=False, methods=["get"], permission_classes=[permissions.AllowAny])
    def summary(self, request):
        worker = get_object_or_404(WorkerProfile, pk=request.query_params.get("worker") or 0)
        qs = Review.objects.filter(worker=worker, is_visible=True)
        agg = qs.aggregate(
            quality=Avg("quality"), punctuality=Avg("punctuality"), communication=Avg("communication"),
            professionalism=Avg("professionalism"), total=Count("id"),
            recommend=Count("id", filter=Q(would_recommend=True)),
        )
        distribution = {str(i): 0 for i in range(1, 6)}
        for row in qs.values("rating").annotate(n=Count("id")):
            distribution[str(row["rating"])] = row["n"]
        total = agg["total"]
        data = {
            "average": worker.average_rating,
            "total": total,
            "distribution": distribution,
            "quality": agg["quality"],
            "punctuality": agg["punctuality"],
            "communication": agg["communication"],
            "professionalism": agg["professionalism"],
            "recommend_percent": round(agg["recommend"] * 100 / total, 1) if total else 0,
        }
        return Response(RatingSummarySerializer(data).data, status=status.HTTP_200_OK)
