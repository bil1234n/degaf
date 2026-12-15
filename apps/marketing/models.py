from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel


class BannerQuerySet(models.QuerySet):
    def live(self, audience=None):
        now = timezone.now()
        qs = self.filter(is_active=True).filter(Q(starts_at__isnull=True) | Q(starts_at__lte=now)).filter(
            Q(ends_at__isnull=True) | Q(ends_at__gte=now))
        if audience:
            qs = qs.filter(audience__in=[Banner.Audience.ALL, audience])
        return qs


class Banner(TimeStampedModel):
    """Promotional slide shown at the top of the app home screen."""

    class Audience(models.TextChoices):
        ALL = "all", _("Everyone")
        GUEST = "guest", _("Guests (not signed in)")
        CUSTOMER = "customer", _("Customers")
        WORKER = "worker", _("Professionals")
        AGENCY = "agency", _("Agency owners")

    class Link(models.TextChoices):
        NONE = "none", _("No link")
        CATEGORY = "category", _("Service category")
        WORKER = "worker", _("Professional profile")
        AGENCY = "agency", _("Agency page")
        SEARCH = "search", _("Search")
        MEMBERSHIP = "membership", _("Membership plans")
        URL = "url", _("Web address")

    class Theme(models.TextChoices):
        NAVY = "navy", _("Navy")
        GOLD = "gold", _("Gold")
        TEAL = "teal", _("Teal")
        PURPLE = "purple", _("Purple")
        CORAL = "coral", _("Coral")

    title = models.CharField(_("title"), max_length=80)
    title_am = models.CharField(_("title (Amharic)"), max_length=80, blank=True)
    subtitle = models.CharField(_("subtitle"), max_length=140, blank=True)
    subtitle_am = models.CharField(_("subtitle (Amharic)"), max_length=140, blank=True)
    cta_label = models.CharField(_("button text"), max_length=30, blank=True)
    cta_label_am = models.CharField(_("button text (Amharic)"), max_length=30, blank=True)
    # Afaan Oromo and Arabic (optional; the English text shows when empty)
    title_om = models.CharField(_("title (Afaan Oromo)"), max_length=80, blank=True)
    title_ar = models.CharField(_("title (Arabic)"), max_length=80, blank=True)
    subtitle_om = models.CharField(_("subtitle (Afaan Oromo)"), max_length=140, blank=True)
    subtitle_ar = models.CharField(_("subtitle (Arabic)"), max_length=140, blank=True)
    cta_label_om = models.CharField(_("button text (Afaan Oromo)"), max_length=30, blank=True)
    cta_label_ar = models.CharField(_("button text (Arabic)"), max_length=30, blank=True)
    image = models.ImageField(_("image"), max_length=255, upload_to="banners/", null=True, blank=True,
                              help_text=_("Optional. Wide picture (about 1200×560). Without it, a branded design is used."))
    icon = models.CharField(_("icon"), max_length=50, default="sparkles", help_text=_("Ionicons name for the design"))
    theme = models.CharField(_("colour"), max_length=10, choices=Theme.choices, default=Theme.NAVY)
    link_type = models.CharField(_("opens"), max_length=12, choices=Link.choices, default=Link.NONE)
    link_value = models.CharField(_("link target"), max_length=255, blank=True,
                                  help_text=_("Category slug, professional ID, agency ID, search words or web address."))
    audience = models.CharField(_("shown to"), max_length=10, choices=Audience.choices, default=Audience.ALL)
    starts_at = models.DateTimeField(_("starts"), null=True, blank=True)
    ends_at = models.DateTimeField(_("ends"), null=True, blank=True)
    sort_order = models.PositiveIntegerField(_("order"), default=0)
    is_active = models.BooleanField(_("active"), default=True)
    views = models.PositiveIntegerField(default=0)
    clicks = models.PositiveIntegerField(default=0)

    objects = BannerQuerySet.as_manager()

    class Meta:
        ordering = ("sort_order", "-created_at")

    def __str__(self):
        return self.title

    @property
    def is_live(self):
        now = timezone.now()
        return self.is_active and (not self.starts_at or self.starts_at <= now) and (not self.ends_at or self.ends_at >= now)

    @property
    def ctr(self):
        return round(self.clicks * 100 / self.views, 1) if self.views else 0


def version_tuple(value):
    """'1.2.10' → (1, 2, 10); anything that isn't a number counts as 0."""
    parts = []
    for piece in str(value or "").strip().lstrip("vV").split(".")[:4]:
        digits = "".join(ch for ch in piece if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


class AppRelease(models.Model):
    """Newest app version in each store and how to tell people about it (one row, Console → Settings).

    "Notify" shows a popup people can close; "Force update" blocks the app until they update.
    """

    class Update(models.TextChoices):
        NONE = "none", _("No popup")
        OPTIONAL = "optional", _("Notify (can be skipped)")
        FORCE = "force", _("Force update")

    android_version = models.CharField(_("latest Android version"), max_length=20, blank=True,
                                       help_text=_("The version now in the Play Store, e.g. 1.2.0"))
    android_update = models.CharField(_("popup on Android"), max_length=10, choices=Update.choices, default=Update.NONE)
    android_url = models.URLField(_("Play Store link"), max_length=300, blank=True,
                                  default="https://play.google.com/store/apps/details?id=com.degaf.app")
    ios_version = models.CharField(_("latest iPhone version"), max_length=20, blank=True,
                                   help_text=_("The version now in the App Store, e.g. 1.2.0"))
    ios_update = models.CharField(_("popup on iPhone"), max_length=10, choices=Update.choices, default=Update.NONE)
    ios_url = models.URLField(_("App Store link"), max_length=300, blank=True,
                              help_text=_("e.g. https://apps.apple.com/app/id1234567890"))
    message = models.CharField(_("message (English)"), max_length=300, blank=True,
                               help_text=_("Optional. What's new, shown in the popup."))
    message_am = models.CharField(_("message (Amharic)"), max_length=300, blank=True)
    message_om = models.CharField(_("message (Afaan Oromo)"), max_length=300, blank=True)
    message_ar = models.CharField(_("message (Arabic)"), max_length=300, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey("accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")

    CACHE_KEY = "app-release"

    class Meta:
        verbose_name = _("app update settings")
        verbose_name_plural = _("app update settings")

    def __str__(self):
        return f"Android {self.android_version or '-'} · iOS {self.ios_version or '-'}"

    def save(self, *args, **kwargs):
        from django.core.cache import cache

        self.pk = 1
        super().save(*args, **kwargs)
        cache.delete(self.CACHE_KEY)

    @classmethod
    def load(cls):
        from django.core.cache import cache

        obj = cache.get(cls.CACHE_KEY)
        if obj is None:
            obj, _created = cls.objects.get_or_create(pk=1)
            cache.set(cls.CACHE_KEY, obj, 300)
        return obj

    def status_for(self, platform, installed=None):
        """What the app on `platform` with version `installed` should show."""
        ios = platform == "ios"
        latest = self.ios_version if ios else self.android_version
        kind = self.ios_update if ios else self.android_update
        url = self.ios_url if ios else self.android_url
        update = kind if latest and url else self.Update.NONE
        if update != self.Update.NONE and installed and version_tuple(installed) >= version_tuple(latest):
            update = self.Update.NONE  # already up to date
        return {"platform": "ios" if ios else "android", "latest_version": latest, "installed_version": installed or "",
                "update": update, "store_url": url, "message": self.message, "message_am": self.message_am,
                "message_om": self.message_om, "message_ar": self.message_ar}
