from rest_framework.routers import DefaultRouter

from .views import AgencyInvitationViewSet, AgencyViewSet

router = DefaultRouter()
router.register("agencies", AgencyViewSet, basename="agency")
router.register("agency-invitations", AgencyInvitationViewSet, basename="agency-invitation")

urlpatterns = router.urls
