"""
Django settings for the Degaf platform.

All environment-specific values are read from environment variables
(or a local `.env` file). See `.env.example` for the full list.
"""
from datetime import timedelta
from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1", "10.0.2.2"]),
    CORS_ALLOWED_ORIGINS=(list, []),
    CORS_ALLOW_ALL_ORIGINS=(bool, False),
)
environ.Env.read_env(BASE_DIR / ".env")

# ---------------------------------------------------------------------------
# Core
# ---------------------------------------------------------------------------
SECRET_KEY = env("SECRET_KEY", default="dev-insecure-change-me-in-production")
DEBUG = env("DEBUG")
ALLOWED_HOSTS = env("ALLOWED_HOSTS")
# Sites allowed to POST forms (console login) when served through another address.
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])
if DEBUG:
    # Development: phones on the same Wi-Fi call the server by the computer's LAN IP
    # (e.g. 192.168.1.20), so accept any host. Production uses the explicit list above.
    ALLOWED_HOSTS = ["*"]
    # Tunnels used for testing on a phone or sharing a demo (ngrok, Cloudflare, localtunnel).
    CSRF_TRUSTED_ORIGINS += [
        "https://*.ngrok-free.app", "https://*.ngrok-free.dev", "https://*.ngrok.app", "https://*.ngrok.io",
        "https://*.trycloudflare.com", "https://*.loca.lt",
    ]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third party
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "django_filters",
    "corsheaders",
    "drf_spectacular",
    # Local apps
    "apps.core",
    "apps.accounts",
    "apps.memberships",
    "apps.agencies",
    "apps.workers",
    "apps.bookings",
    "apps.reviews",
    "apps.notifications",
    "apps.payments",
    "apps.marketing",
    "apps.web",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "apps.core.middleware.ApiLanguageMiddleware",  # the app's language (incl. Afaan Oromo, Arabic) for API answers
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.core.middleware.UploadErrorMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# ---------------------------------------------------------------------------
# Database — PostgreSQL
# ---------------------------------------------------------------------------
DATABASES = {
    "default": env.db(
        "DATABASE_URL",
        default="postgres://degaf:degaf@localhost:5432/degaf",
    )
}
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)

AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = ["apps.accounts.backends.PhoneOrEmailBackend"]
LOGIN_URL = "/console/login/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ---------------------------------------------------------------------------
# Internationalisation
# ---------------------------------------------------------------------------
LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English"), ("am", "አማርኛ")]
LOCALE_PATHS = [BASE_DIR / "locale"]
LANGUAGE_COOKIE_NAME = "degaf_language"
TIME_ZONE = env("TIME_ZONE", default="Africa/Addis_Ababa")
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# Static & media
# ---------------------------------------------------------------------------
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024  # 10 MB
FILE_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

# Cloudinary: when CLOUDINARY_URL is set, every upload (photos, certificates,
# documents, logos) is stored on Cloudinary instead of the local media folder.
CLOUDINARY_URL = env("CLOUDINARY_URL", default="")
CLOUDINARY_FOLDER = env("CLOUDINARY_FOLDER", default="degaf")
if CLOUDINARY_URL:
    STORAGES["default"] = {"BACKEND": "apps.core.storage.CloudinaryMediaStorage"}

# ---------------------------------------------------------------------------
# Django REST Framework
# ---------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticatedOrReadOnly",),
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ),
    "DEFAULT_PAGINATION_CLASS": "apps.core.pagination.StandardPagination",
    "PAGE_SIZE": 20,
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {"anon": "60/min", "user": "300/min", "auth": "10/min",
                               "pin": "30/min", "pin_reset": "5/hour", "route": "40/min",
                               "places": "90/min",
                               "manual_payment": "12/hour"},
    "EXCEPTION_HANDLER": "apps.core.exceptions.api_exception_handler",
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env.int("JWT_ACCESS_MINUTES", default=60)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=env.int("JWT_REFRESH_DAYS", default=30)),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Degaf API",
    "DESCRIPTION": "Professional platform connecting skilled workers with customers.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "ENUM_NAME_OVERRIDES": {
        "BookingStatusEnum": "apps.bookings.models.Booking.Status",
        "BookingPaymentMethodEnum": "apps.bookings.models.Booking.PaymentMethod",
        "SubscriptionStatusEnum": "apps.memberships.models.Subscription.Status",
        "InvitationStatusEnum": "apps.agencies.models.AgencyInvitation.Status",
        "ReviewStatusEnum": "apps.agencies.models.VerificationStatus",
        "WorkerVerificationEnum": "apps.workers.models.WorkerProfile.Verification",
    },
}

# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------
CORS_ALLOWED_ORIGINS = env("CORS_ALLOWED_ORIGINS")
CORS_ALLOW_ALL_ORIGINS = env("CORS_ALLOW_ALL_ORIGINS") or DEBUG
# The app sends this header so ngrok's free plan returns the API instead of its warning page.
from corsheaders.defaults import default_headers  # noqa: E402

CORS_ALLOW_HEADERS = (*default_headers, "ngrok-skip-browser-warning")

# ---------------------------------------------------------------------------
# Platform business settings
# ---------------------------------------------------------------------------
PLATFORM = {
    "CURRENCY": env("PLATFORM_CURRENCY", default="ETB"),
    # Commission used when a worker has no active membership plan.
    "DEFAULT_COMMISSION_PERCENT": env.float("DEFAULT_COMMISSION_PERCENT", default=15.0),
    # Days a customer has to leave a review after completion (0 = unlimited).
    "REVIEW_WINDOW_DAYS": env.int("REVIEW_WINDOW_DAYS", default=30),
}
EXPO_PUSH_ENABLED = env.bool("EXPO_PUSH_ENABLED", default=True)  # Expo needs no key; phones without a token are skipped

# Public address of this server, used in payment callbacks (e.g. https://api.degaf.com)
SITE_URL = env("SITE_URL", default="http://127.0.0.1:8000").rstrip("/")

# ---------------------------------------------------------------------------
# Chapa payment gateway (https://dashboard.chapa.co → Settings → API)
# ---------------------------------------------------------------------------
CHAPA = {
    "SECRET_KEY": env("CHAPA_SECRET_KEY", default=""),
    "PUBLIC_KEY": env("CHAPA_PUBLIC_KEY", default=""),
    # The "secret hash" you set for webhooks in the Chapa dashboard
    "WEBHOOK_SECRET": env("CHAPA_WEBHOOK_SECRET", default=""),
    "BASE_URL": env("CHAPA_BASE_URL", default="https://api.chapa.co/v1").rstrip("/"),
    "TIMEOUT": env.int("CHAPA_TIMEOUT", default=20),
}
# Deep link the mobile app listens on after checkout
APP_RETURN_URL = env("APP_RETURN_URL", default="degaf://payment")
# Without Chapa keys, DEBUG servers show a local test checkout so the booking flow can be tried end to end.
CHAPA_TEST_MODE = env.bool("CHAPA_TEST_MODE", default=DEBUG)

# ---------------------------------------------------------------------------
# Manual payments (transfer + receipt): checked with the bank through links.et (https://links.et).
# Without a key every transfer waits for a person to check it (console → Manual payments).
# ---------------------------------------------------------------------------
# .strip(): a key pasted with a space or line break (Vercel shows a ⚠ for that) would otherwise be refused.
LINKS_ET_API_KEY = env("LINKS_ET_API_KEY", default="").strip()
LINKS_ET_URL = env("LINKS_ET_URL", default="https://links.et").strip()
LINKS_ET_WAIT_MS = env.int("LINKS_ET_WAIT_MS", default=8000)
# A screenshot is first read by links.et's AI, then the bank is asked: wait this long (seconds) for that answer.
# A slower answer isn't lost: the payment shows "Pending" and links.et sends the result to our webhook.
LINKS_ET_IMAGE_TIMEOUT = env.int("LINKS_ET_IMAGE_TIMEOUT", default=25)
# Signing secret of links.et webhooks (whsec_…, links.et → Webhooks). Optional: without it the server fetches it
# from links.et with the API key.
LINKS_ET_WEBHOOK_SECRET = env("LINKS_ET_WEBHOOK_SECRET", default="").strip()
# Receipts a customer may send for one payment (each one costs a bank check). After that: Chapa only.
MANUAL_PAYMENT_MAX_TRIES = env.int("MANUAL_PAYMENT_MAX_TRIES", default=2)

# ---------------------------------------------------------------------------
# Place search for the map picker (see apps/core/places.py); empty URL turns a service off
# ---------------------------------------------------------------------------
PLACES = {
    "PHOTON": env("PLACES_URL_PHOTON", default="https://photon.komoot.io"),
    "NOMINATIM": env("PLACES_URL_NOMINATIM", default="https://nominatim.openstreetmap.org"),
    "TIMEOUT": env.int("PLACES_TIMEOUT", default=6),
    "USER_AGENT": env("PLACES_USER_AGENT", default="Degaf/1.0 (service marketplace, Addis Ababa)"),
}

# ---------------------------------------------------------------------------
# Road routes for in-app directions and live arrival times (OSRM + Valhalla, see apps/core/routing.py)
# ---------------------------------------------------------------------------
ROUTING = {
    "CAR": env("ROUTING_URL_CAR", default="https://routing.openstreetmap.de/routed-car"),
    "FOOT": env("ROUTING_URL_FOOT", default="https://routing.openstreetmap.de/routed-foot"),
    # Second engine, asked at the same time; the better route wins. Empty turns it off.
    "VALHALLA": env("ROUTING_URL_VALHALLA", default="https://valhalla1.openstreetmap.de"),
    "TIMEOUT": env.int("ROUTING_TIMEOUT", default=8),
    "USER_AGENT": env("ROUTING_USER_AGENT", default="Degaf/1.0 (service marketplace, Addis Ababa)"),
    # Map data assumes empty roads: driving times are multiplied by this for city traffic.
    "CAR_TRAFFIC_FACTOR": env.float("ROUTING_CAR_TRAFFIC_FACTOR", default=1.3),
    # Walking pace used for walking times.
    "WALK_SPEED_KMH": env.float("ROUTING_WALK_SPEED_KMH", default=4.8),
}

# The default Django admin UI is replaced by the Degaf console (/console/).
# Set DJANGO_ADMIN_ENABLED=True to expose it at /system/django-admin/ for emergencies.
DJANGO_ADMIN_ENABLED = env.bool("DJANGO_ADMIN_ENABLED", default=False)
# Shown on the privacy, terms and support pages and in the app.
SUPPORT_EMAIL = env("SUPPORT_EMAIL", default="support@degaf.com")
SUPPORT_PHONE = env("SUPPORT_PHONE", default="")

# ---------------------------------------------------------------------------
# Security (production)
# ---------------------------------------------------------------------------
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=0)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"simple": {"format": "[{asctime}] {levelname} {name}: {message}", "style": "{"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "simple"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")},
}
