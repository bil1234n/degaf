from django.contrib import admin
from django.utils import timezone

from apps.notifications.services import notify

from .models import Agency, AgencyInvitation, VerificationStatus


@admin.register(Agency)
class AgencyAdmin(admin.ModelAdmin):
    list_display = ("name", "agency_type", "owner", "city", "verification_status", "average_rating",
                    "completed_jobs", "is_active", "created_at")
    list_filter = ("agency_type", "verification_status", "is_active", "city")
    search_fields = ("name", "license_number", "tin_number", "owner__phone")
    readonly_fields = ("slug", "average_rating", "total_reviews", "completed_jobs", "verified_at")
    autocomplete_fields = ("owner",)
    actions = ("verify", "reject")

    @admin.action(description="Mark selected agencies as verified")
    def verify(self, request, queryset):
        for agency in queryset:
            agency.verification_status = VerificationStatus.VERIFIED
            agency.verified_at = timezone.now()
            agency.save()
            notify(agency.owner, "Agency verified", "%(agency)s is now a verified agency.", kind="verification",
                   params={"agency": agency.name})

    @admin.action(description="Reject selected agencies")
    def reject(self, request, queryset):
        queryset.update(verification_status=VerificationStatus.REJECTED)


@admin.register(AgencyInvitation)
class AgencyInvitationAdmin(admin.ModelAdmin):
    list_display = ("agency", "worker", "direction", "status", "created_at", "responded_at")
    list_filter = ("direction", "status")
