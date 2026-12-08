from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from apps.core.models import TimeStampedModel

stars = [MinValueValidator(1), MaxValueValidator(5)]


class Review(TimeStampedModel):
    """Customer rating of a completed booking (one review per booking)."""

    booking = models.OneToOneField("bookings.Booking", on_delete=models.CASCADE, related_name="review")
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reviews_written")
    worker = models.ForeignKey("workers.WorkerProfile", on_delete=models.CASCADE, related_name="reviews")

    rating = models.PositiveSmallIntegerField(validators=stars)
    # Detailed scores from earlier app versions; the app now asks for the overall star rating only.
    quality = models.PositiveSmallIntegerField(validators=stars, null=True, blank=True)
    punctuality = models.PositiveSmallIntegerField(validators=stars, null=True, blank=True)
    communication = models.PositiveSmallIntegerField(validators=stars, null=True, blank=True)
    professionalism = models.PositiveSmallIntegerField(validators=stars, null=True, blank=True)
    comment = models.TextField(blank=True, max_length=2000)
    would_recommend = models.BooleanField(default=True)

    worker_reply = models.TextField(blank=True, max_length=1000)
    replied_at = models.DateTimeField(null=True, blank=True)
    is_visible = models.BooleanField(default=True, help_text="Hide abusive reviews without deleting them")

    class Meta:
        ordering = ("-created_at",)
        indexes = [models.Index(fields=["worker", "is_visible"])]

    def __str__(self):
        return f"{self.rating}★ for {self.worker} ({self.booking.reference})"
