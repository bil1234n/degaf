from django.contrib import admin

from .models import Review


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ("booking", "worker", "reviewer", "rating", "would_recommend", "is_visible", "created_at")
    list_filter = ("rating", "is_visible", "would_recommend")
    list_editable = ("is_visible",)
    search_fields = ("comment", "worker__user__first_name", "reviewer__first_name", "booking__reference")
    readonly_fields = ("booking", "reviewer", "worker")
