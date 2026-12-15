from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext
from rest_framework import serializers

from apps.accounts.serializers import PublicUserSerializer
from apps.bookings.models import Booking

from .models import Review


class ReviewSerializer(serializers.ModelSerializer):
    reviewer = PublicUserSerializer(read_only=True)
    category = serializers.CharField(source="booking.category.name", read_only=True)

    class Meta:
        model = Review
        fields = (
            "id", "booking", "reviewer", "worker", "category", "rating", "quality", "punctuality",
            "communication", "professionalism", "comment", "would_recommend", "worker_reply",
            "replied_at", "created_at",
        )
        read_only_fields = ("worker", "worker_reply", "replied_at")

    def validate_booking(self, booking):
        user = self.context["request"].user
        if booking.customer_id != user.id:
            raise serializers.ValidationError(gettext("You can only review your own bookings."))
        if booking.status not in Booking.WORK_DONE_STATUSES:
            raise serializers.ValidationError(gettext("You can rate the professional once the job is done."))
        if Review.objects.filter(booking=booking).exists():
            raise serializers.ValidationError(gettext("This booking has already been reviewed."))
        window = settings.PLATFORM.get("REVIEW_WINDOW_DAYS") or 0
        done_at = booking.work_done_at or booking.completed_at
        if window and done_at and done_at < timezone.now() - timedelta(days=window):
            raise serializers.ValidationError(gettext("Reviews must be left within %(n)s days of completion.") % {"n": window})
        return booking

    def create(self, validated):
        booking = validated["booking"]
        # One star rating is all the app asks for; "would recommend" follows from it (4–5 stars).
        validated.setdefault("would_recommend", validated["rating"] >= 4)
        return Review.objects.create(reviewer=self.context["request"].user, worker=booking.worker, **validated)


class ReplySerializer(serializers.Serializer):
    reply = serializers.CharField(max_length=1000)


class RatingSummarySerializer(serializers.Serializer):
    average = serializers.DecimalField(max_digits=3, decimal_places=2)
    total = serializers.IntegerField()
    distribution = serializers.DictField(child=serializers.IntegerField())
    quality = serializers.FloatField(allow_null=True)
    punctuality = serializers.FloatField(allow_null=True)
    communication = serializers.FloatField(allow_null=True)
    professionalism = serializers.FloatField(allow_null=True)
    recommend_percent = serializers.FloatField()
