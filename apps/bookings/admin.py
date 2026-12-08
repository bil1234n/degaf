from django.contrib import admin

from .models import Booking, BookingEvent


class BookingEventInline(admin.TabularInline):
    model = BookingEvent
    extra = 0
    readonly_fields = ("from_status", "to_status", "actor", "note", "created_at")
    can_delete = False


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ("reference", "title", "customer", "worker", "category", "scheduled_date", "status",
                    "quoted_price", "final_price", "payment_status", "created_at")
    list_filter = ("status", "payment_status", "payment_method", "category", "city")
    search_fields = ("reference", "title", "customer__phone", "worker__user__phone", "worker__user__first_name")
    date_hierarchy = "created_at"
    readonly_fields = ("reference", "public_id", "commission_percent", "commission_amount", "worker_earning",
                       "accepted_at", "started_at", "completed_at", "cancelled_at", "paid_at")
    autocomplete_fields = ("customer", "worker", "agency")
    inlines = (BookingEventInline,)
