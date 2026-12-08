from rest_framework.routers import DefaultRouter

from .views import (CredentialViewSet, FavoriteViewSet, NearbyView, PortfolioViewSet, ServiceCategoryViewSet,
                    WorkerViewSet)

router = DefaultRouter()
router.register("categories", ServiceCategoryViewSet, basename="category")
router.register("workers", WorkerViewSet, basename="worker")
router.register("my/credentials", CredentialViewSet, basename="my-credential")
router.register("my/portfolio", PortfolioViewSet, basename="my-portfolio")
router.register("my/favorites", FavoriteViewSet, basename="my-favorite")
router.register("nearby", NearbyView, basename="nearby")

urlpatterns = router.urls
