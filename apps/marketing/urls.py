from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import AppVersionView, BannerViewSet

router = DefaultRouter()
router.register("banners", BannerViewSet, basename="banner")
urlpatterns = [path("app/version/", AppVersionView.as_view(), name="app-version"), *router.urls]
