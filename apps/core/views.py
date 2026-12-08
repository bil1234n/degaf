from django.db import connection
from django.db.models import Avg
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView


class HealthView(APIView):
    permission_classes = (AllowAny,)
    authentication_classes = ()

    @extend_schema(responses={200: dict})
    def get(self, request):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return Response({"status": "ok", "service": "degaf-api"})


class PlatformStatsView(APIView):
    """Public counters shown on the mobile home screen."""

    permission_classes = (AllowAny,)

    @extend_schema(responses={200: dict})
    def get(self, request):
        from apps.agencies.models import Agency
        from apps.bookings.models import Booking
        from apps.workers.models import ServiceCategory, WorkerProfile

        workers = WorkerProfile.objects.filter(is_active=True)
        return Response(
            {
                "workers": workers.count(),
                "verified_workers": workers.filter(verification_status="verified").count(),
                "agencies": Agency.objects.filter(is_active=True).count(),
                "categories": ServiceCategory.objects.filter(is_active=True).count(),
                "completed_jobs": Booking.objects.filter(status=Booking.Status.COMPLETED).count(),
                "average_rating": round(workers.aggregate(v=Avg("average_rating"))["v"] or 0, 2),
            }
        )


class RouteThrottle(ScopedRateThrottle):
    scope = "route"


class RouteView(APIView):
    """Road route between two points for in-app directions.

    GET /api/v1/route/?from=9.01,38.76&to=9.03,38.74&mode=car|foot[&heading=90&speed=8]
    Returns distance_m, a realistic duration_s for that way of travelling, geometry ([[lng, lat], ...]),
    turn-by-turn steps and up to two `alternatives`. While driving, pass the phone's heading (degrees) and
    speed (m/s) so the route starts in the direction the car is going.
    """

    permission_classes = (AllowAny,)
    throttle_classes = (RouteThrottle,)

    @staticmethod
    def _point(value):
        try:
            lat, lng = (float(x) for x in (value or "").split(","))
        except ValueError:
            return None
        return (lat, lng) if -90 <= lat <= 90 and -180 <= lng <= 180 else None

    @extend_schema(responses={200: dict})
    def get(self, request):
        from .routing import get_route

        from .routing import normalise_mode

        start, end = self._point(request.query_params.get("from")), self._point(request.query_params.get("to"))
        if not start or not end:
            return Response({"detail": "Use from=lat,lng and to=lat,lng."}, status=400)
        mode = normalise_mode(request.query_params.get("mode", "car"))
        heading = None
        try:
            speed = float(request.query_params.get("speed") or 0)
            if mode == "car" and speed >= 2.5 and request.query_params.get("heading") not in (None, ""):
                heading = float(request.query_params["heading"]) % 360  # moving: start the way the car faces
        except ValueError:
            heading = None
        return Response(get_route(start, end, mode, heading=heading))


class PlacesThrottle(ScopedRateThrottle):
    scope = "places"


class PlaceSearchView(APIView):
    """Find a place by name, street or building for the map picker.

    GET /api/v1/places/?q=arat kilo[&lat=9.01&lng=38.76&lang=en]  →  {"results": [{name, detail, latitude, longitude, kind}]}
    """

    permission_classes = (AllowAny,)
    throttle_classes = (PlacesThrottle,)

    @extend_schema(responses={200: dict})
    def get(self, request):
        from . import places
        from .geo import valid_point

        near = valid_point(request.query_params.get("lat"), request.query_params.get("lng"))
        lang = (request.query_params.get("lang") or "en")[:5]
        return Response({"results": places.search(request.query_params.get("q", ""), near, lang)})


class PlaceReverseView(APIView):
    """Readable name of a point. GET /api/v1/places/reverse/?lat=9.03&lng=38.76  →  {name, detail}"""

    permission_classes = (AllowAny,)
    throttle_classes = (PlacesThrottle,)

    @extend_schema(responses={200: dict})
    def get(self, request):
        from . import places

        return Response(places.reverse(request.query_params.get("lat"), request.query_params.get("lng"),
                                       (request.query_params.get("lang") or "en")[:5]))
