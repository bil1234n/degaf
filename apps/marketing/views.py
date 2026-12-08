from django.db.models import F
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import permissions, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Banner
from .serializers import BannerSerializer


class BannerViewSet(viewsets.ReadOnlyModelViewSet):
    """Home-screen banners for the current user (or guest). Managed in the console."""

    serializer_class = BannerSerializer
    permission_classes = (permissions.AllowAny,)
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        audience = (user.role if user.role != "admin" else None) if user.is_authenticated else Banner.Audience.GUEST
        return Banner.objects.live(audience)[:8]

    @extend_schema(parameters=[OpenApiParameter("ids", str, description="Comma-separated banner ids that were shown")])
    def list(self, request, *args, **kwargs):
        qs = list(self.get_queryset())
        Banner.objects.filter(pk__in=[b.pk for b in qs]).update(views=F("views") + 1)
        return Response(self.get_serializer(qs, many=True).data)

    @extend_schema(request=None, responses={204: None})
    @action(detail=True, methods=["post"])
    def click(self, request, pk=None):
        Banner.objects.filter(pk=pk).update(clicks=F("clicks") + 1)
        return Response(status=204)


class AppVersionView(APIView):
    """GET ?platform=android|ios&version=1.0.0 → whether the app should ask people to update.

    update: "none", "optional" (popup with "Later") or "force" (the app can't be used until updated).
    """

    permission_classes = (permissions.AllowAny,)
    authentication_classes = ()

    @extend_schema(parameters=[OpenApiParameter("platform", str), OpenApiParameter("version", str)],
                   responses={200: dict})
    def get(self, request):
        from .models import AppRelease

        platform = (request.query_params.get("platform") or "android").lower()
        return Response(AppRelease.load().status_for(platform, request.query_params.get("version", "")[:20]))
