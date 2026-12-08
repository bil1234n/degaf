from django.contrib import admin

from .models import MembershipPlan, Subscription


@admin.register(MembershipPlan)
class MembershipPlanAdmin(admin.ModelAdmin):
    list_display = ("name", "audience", "tier", "price_monthly", "price_yearly", "commission_percent",
                    "featured_listing", "is_active", "sort_order")
    list_filter = ("audience", "tier", "is_active")
    list_editable = ("is_active", "sort_order")
    prepopulated_fields = {"slug": ("name",)}


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ("user", "plan", "billing_cycle", "status", "amount", "started_at", "expires_at")
    list_filter = ("status", "billing_cycle", "plan")
    search_fields = ("user__phone", "user__first_name", "payment_reference")
    autocomplete_fields = ("user",)
    actions = ("activate_selected",)

    @admin.action(description="Activate selected subscriptions (payment received)")
    def activate_selected(self, request, queryset):
        for sub in queryset:
            sub.activate()
        self.message_user(request, f"{queryset.count()} subscription(s) activated.")
