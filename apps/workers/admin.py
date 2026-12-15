from django.contrib import admin
from django.utils import timezone
from django.utils.html import format_html

from apps.notifications.services import notify

from .models import Credential, FavoriteWorker, PortfolioItem, ServiceCategory, WorkerProfile
from .services import refresh_verification, refresh_worker_stats


@admin.register(ServiceCategory)
class ServiceCategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "name_am", "slug", "icon", "swatch", "is_active", "sort_order")
    list_editable = ("is_active", "sort_order")
    prepopulated_fields = {"slug": ("name",)}
    search_fields = ("name", "name_am", "name_om", "name_ar")

    @admin.display(description="Color")
    def swatch(self, obj):
        return format_html('<span style="display:inline-block;width:18px;height:18px;border-radius:4px;'
                           'background:{}"></span>', obj.color)


class CredentialInline(admin.TabularInline):
    model = Credential
    extra = 0
    fields = ("credential_type", "title", "institution", "year_obtained", "document", "status")


class PortfolioInline(admin.TabularInline):
    model = PortfolioItem
    extra = 0


@admin.register(WorkerProfile)
class WorkerProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "primary_category", "qualification_level", "employment_type", "agency", "city",
                    "verification_status", "average_rating", "completed_jobs", "success_rate", "is_featured",
                    "is_available")
    list_filter = ("verification_status", "qualification_level", "employment_type", "is_available",
                   "is_featured", "city", "primary_category")
    search_fields = ("user__first_name", "user__last_name", "user__phone", "headline")
    autocomplete_fields = ("user", "agency")
    filter_horizontal = ("categories",)
    readonly_fields = ("average_rating", "total_reviews", "total_bookings", "completed_jobs", "cancelled_jobs",
                       "success_rate", "rank_score", "profile_views")
    inlines = (CredentialInline, PortfolioInline)
    actions = ("verify_workers", "reject_workers", "recalculate_stats")

    @admin.action(description="Verify selected workers")
    def verify_workers(self, request, queryset):
        for worker in queryset:
            worker.verification_status = WorkerProfile.Verification.VERIFIED
            worker.save(update_fields=["verification_status"])
            refresh_worker_stats(worker)
            notify(worker.user, "You're verified!", "Your profile now shows the verified badge.", kind="verification")

    @admin.action(description="Reject verification for selected workers")
    def reject_workers(self, request, queryset):
        queryset.update(verification_status=WorkerProfile.Verification.REJECTED)

    @admin.action(description="Recalculate rating, success rate and ranking")
    def recalculate_stats(self, request, queryset):
        for worker in queryset:
            refresh_worker_stats(worker)


@admin.register(Credential)
class CredentialAdmin(admin.ModelAdmin):
    list_display = ("title", "worker", "credential_type", "institution", "year_obtained", "status", "created_at")
    list_filter = ("status", "credential_type")
    search_fields = ("title", "institution", "worker__user__first_name", "worker__user__phone")
    actions = ("approve", "reject")

    @admin.action(description="Approve selected credentials")
    def approve(self, request, queryset):
        for credential in queryset.select_related("worker__user"):
            credential.status = Credential.Status.VERIFIED
            credential.reviewed_by = request.user
            credential.reviewed_at = timezone.now()
            credential.save()
            refresh_verification(credential.worker)
            notify(credential.worker.user, "Credential approved", "“%(title)s” has been verified.",
                   kind="verification", data={"credential_id": credential.id}, params={"title": credential.title})

    @admin.action(description="Reject selected credentials")
    def reject(self, request, queryset):
        queryset.update(status=Credential.Status.REJECTED, reviewed_by=request.user, reviewed_at=timezone.now())


admin.site.register(PortfolioItem)
admin.site.register(FavoriteWorker)
