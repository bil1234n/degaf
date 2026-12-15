from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import ManualPaymentViewSet, PaymentAccountViewSet, PaymentViewSet, chapa_webhook, links_et_webhook

router = DefaultRouter()
router.register("payments", PaymentViewSet, basename="payment")
router.register("manual-payments", ManualPaymentViewSet, basename="manual-payment")
router.register("payment-accounts", PaymentAccountViewSet, basename="payment-account")

urlpatterns = [
    path("payments/chapa/webhook/", chapa_webhook, name="chapa-webhook"),
    path("payments/links-et/webhook/", links_et_webhook, name="links-et-webhook"),
    *router.urls,
]
