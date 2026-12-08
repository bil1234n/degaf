from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path, re_path
from django.views.generic import RedirectView
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView

from apps.core.views import HealthView, PlaceReverseView, PlaceSearchView, PlatformStatsView, RouteView
from apps.payments.views import payment_return, payment_test_checkout
from apps.web.views_public import api_not_found

admin.site.site_header = "Degaf Administration"
admin.site.site_title = "Degaf Admin"
admin.site.index_title = "Platform management"

api_v1 = [
    path("health/", HealthView.as_view(), name="health"),
    path("stats/", PlatformStatsView.as_view(), name="platform-stats"),
    path("route/", RouteView.as_view(), name="route"),
    path("places/", PlaceSearchView.as_view(), name="places"),
    path("places/reverse/", PlaceReverseView.as_view(), name="places-reverse"),
    path("auth/", include("apps.accounts.urls")),
    path("", include("apps.workers.urls")),
    path("", include("apps.agencies.urls")),
    path("", include("apps.memberships.urls")),
    path("", include("apps.bookings.urls")),
    path("", include("apps.reviews.urls")),
    path("", include("apps.notifications.urls")),
    path("", include("apps.payments.urls")),
    path("", include("apps.marketing.urls")),
]

urlpatterns = [
    # The Degaf console replaces the Django admin UI.
    path("admin/", RedirectView.as_view(url="/console/", permanent=False)),
    path("payments/return/<str:tx_ref>/", payment_return, name="payment-return"),
    path("payments/test-checkout/<str:tx_ref>/", payment_test_checkout, name="payment-test-checkout"),
    path("api/v1/", include(api_v1)),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),
    # Unknown /api/... addresses answer in JSON (also in DEBUG), never with an HTML page.
    re_path(r"^api/", api_not_found),
    path("", include("apps.web.urls")),
]

handler404 = "apps.web.views_public.not_found"
handler500 = "apps.web.views_public.server_error"

if settings.DJANGO_ADMIN_ENABLED:
    urlpatterns.insert(0, path("system/django-admin/", admin.site.urls))

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
