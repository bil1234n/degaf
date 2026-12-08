from django.urls import path
from rest_framework_simplejwt.views import TokenRefreshView

from . import pin, views

urlpatterns = [
    path("register/", views.RegisterView.as_view(), name="register"),
    path("login/", views.LoginView.as_view(), name="login"),
    path("phone/check/", pin.PhoneCheckView.as_view(), name="phone-check"),
    path("pin/login/", pin.PinLoginView.as_view(), name="pin-login"),
    path("pin/register/", pin.PinRegisterView.as_view(), name="pin-register"),
    path("pin/forgot/", pin.PinForgotView.as_view(), name="pin-forgot"),
    path("pin/reset/", pin.PinResetView.as_view(), name="pin-reset"),
    path("pin/change/", pin.PinChangeView.as_view(), name="pin-change"),
    path("delete-account/", pin.DeleteAccountView.as_view(), name="delete-account"),
    path("refresh/", TokenRefreshView.as_view(), name="token-refresh"),
    path("logout/", views.LogoutView.as_view(), name="logout"),
    path("me/", views.MeView.as_view(), name="me"),
    path("change-password/", views.ChangePasswordView.as_view(), name="change-password"),
    path("push-token/", views.PushTokenView.as_view(), name="push-token"),
]
