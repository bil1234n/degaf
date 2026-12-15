from datetime import timedelta
from decimal import Decimal

from django.utils import timezone
from django.utils.translation import gettext
from rest_framework import serializers

from apps.accounts.serializers import PublicUserSerializer
from apps.workers.models import ServiceCategory, WorkerProfile
from apps.workers.serializers import ServiceCategorySerializer, WorkerListSerializer

from .models import Booking, BookingEvent
from .texts import shown


class BookingEventSerializer(serializers.ModelSerializer):
    actor_name = serializers.CharField(source="actor.full_name", read_only=True, default="")

    class Meta:
        model = BookingEvent
        fields = ("id", "from_status", "to_status", "actor_name", "note", "created_at")

    def to_representation(self, event):
        data = super().to_representation(event)
        data["note"] = shown(data.get("note"))  # saved in English, shown in the app's language
        return data


class BookingSerializer(serializers.ModelSerializer):
    customer = PublicUserSerializer(read_only=True)
    dispute_reason_label = serializers.CharField(source="get_dispute_reason_display", read_only=True)
    worker = WorkerListSerializer(read_only=True)
    category = ServiceCategorySerializer(read_only=True)
    agency_name = serializers.CharField(source="agency.name", read_only=True, default=None)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    amount_due = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    balance_due = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    has_review = serializers.SerializerMethodField()
    # Numbers, not strings: the app draws them on maps.
    latitude = serializers.FloatField(read_only=True)
    longitude = serializers.FloatField(read_only=True)
    payment_due_at = serializers.SerializerMethodField()
    is_tracking = serializers.BooleanField(read_only=True)
    area = serializers.SerializerMethodField()

    class Meta:
        model = Booking
        fields = (
            "id", "public_id", "reference", "customer", "worker", "agency_name", "category", "title",
            "description", "city", "address", "area", "latitude", "longitude", "location_source", "scheduled_date",
            "scheduled_time", "is_asap", "estimated_units", "price_unit", "unit_rate", "quoted_price", "final_price",
            "amount_due", "commission_percent", "commission_amount", "worker_earning", "balance_due",
            "fee_status", "fee_paid_at", "fee_refunded_at", "fee_refund_note", "payment_due_at",
            "payment_method", "payment_status", "paid_at", "payout_status", "status", "status_label",
            "worker_note", "cancellation_reason", "cancelled_by", "accepted_at", "on_the_way_at", "arrived_at",
            "started_at", "work_done_at", "completed_at", "cancelled_at", "created_at", "has_review", "is_tracking",
            "dispute_reason", "dispute_reason_label", "dispute_details", "disputed_by", "disputed_at", "trip_mode",
        )
        read_only_fields = fields

    def get_has_review(self, obj) -> bool:
        return hasattr(obj, "review")

    def get_payment_due_at(self, obj):
        if obj.status != Booking.Status.AWAITING_PAYMENT:
            return None
        from .services import payment_deadline

        return payment_deadline(obj)

    def get_area(self, obj) -> str:
        from apps.core.geo import nearest_area

        return nearest_area(obj.latitude, obj.longitude) or obj.city

    def to_representation(self, obj):
        data = super().to_representation(obj)
        # The professional sees the exact place from the request on (to decide and to navigate there);
        # after a request is declined or cancelled only the area and a rounded point (~1 km) stay visible.
        request = self.context.get("request")
        viewer = getattr(request, "user", None)
        hidden = (viewer is not None and viewer.is_authenticated and viewer.pk != obj.customer_id
                  and not viewer.is_staff and obj.status not in Booking.LOCATION_STATUSES)
        data["location_exact"] = not hidden
        if data.get("cancellation_reason"):
            data["cancellation_reason"] = shown(data["cancellation_reason"])
        if hidden:
            data["address"] = data["area"]
            for key in ("latitude", "longitude"):
                if data.get(key) is not None:
                    data[key] = round(data[key], 2)
        return data


class BookingDetailSerializer(BookingSerializer):
    events = BookingEventSerializer(many=True, read_only=True)
    customer_phone = serializers.SerializerMethodField()
    worker_phone = serializers.SerializerMethodField()

    class Meta(BookingSerializer.Meta):
        fields = BookingSerializer.Meta.fields + ("events", "customer_phone", "worker_phone")
        read_only_fields = fields

    def _contact_visible(self, obj) -> bool:
        # Phone numbers are shared once the booking is confirmed (booking fee paid, or request accepted).
        return obj.status in Booking.CONTACT_STATUSES

    def get_customer_phone(self, obj) -> str | None:
        return obj.customer.phone if self._contact_visible(obj) else None

    def get_worker_phone(self, obj) -> str | None:
        return obj.worker.user.phone if self._contact_visible(obj) else None


class BookingCreateSerializer(serializers.ModelSerializer):
    worker = serializers.PrimaryKeyRelatedField(queryset=WorkerProfile.objects.filter(is_active=True))
    category = serializers.PrimaryKeyRelatedField(queryset=ServiceCategory.objects.filter(is_active=True))
    latitude = serializers.FloatField(required=False, allow_null=True, min_value=-90, max_value=90)
    longitude = serializers.FloatField(required=False, allow_null=True, min_value=-180, max_value=180)
    location_source = serializers.ChoiceField(choices=("gps", "map", "address"), required=False, default="address")
    # The map pin is enough; the written address is optional.
    address = serializers.CharField(required=False, allow_blank=True, max_length=255)
    is_asap = serializers.BooleanField(required=False, default=False)
    scheduled_date = serializers.DateField(required=False, allow_null=True)

    class Meta:
        model = Booking
        fields = (
            "worker", "category", "title", "description", "city", "address", "latitude", "longitude",
            "location_source", "scheduled_date", "scheduled_time", "is_asap", "estimated_units", "payment_method",
        )

    def validate(self, attrs):
        from apps.core.geo import nearest_area

        for key in ("latitude", "longitude"):
            if attrs.get(key) is not None:
                attrs[key] = Decimal(str(round(attrs[key], 6)))
        has_point = attrs.get("latitude") is not None and attrs.get("longitude") is not None
        address = (attrs.get("address") or "").strip()
        if not address and not has_point:
            raise serializers.ValidationError({"address": gettext("Show where the job is: use your location or pick it on the map.")})
        if not address:
            area = nearest_area(attrs["latitude"], attrs["longitude"])
            address = f"Pinned on the map · {area}" if area else "Pinned on the map"
        attrs["address"] = address[:255]

        now = timezone.localtime()
        if attrs.get("is_asap"):
            # "Now": today, from this moment.
            attrs["scheduled_date"] = now.date()
            attrs["scheduled_time"] = now.time().replace(second=0, microsecond=0)
        else:
            day = attrs.get("scheduled_date")
            if day is None:
                raise serializers.ValidationError({"scheduled_date": gettext("Choose a date, or book for now.")})
            when = attrs.get("scheduled_time")
            if day == now.date() and when is not None and (now.hour * 60 + now.minute) - (when.hour * 60 + when.minute) > 10:
                raise serializers.ValidationError({"scheduled_time": gettext("That time has already passed today.")})
        return attrs

    def validate_scheduled_date(self, value):
        if value is None:
            return value
        if value < timezone.localdate():
            raise serializers.ValidationError(gettext("The date cannot be in the past."))
        if value > timezone.localdate() + timedelta(days=120):
            raise serializers.ValidationError(gettext("Choose a date within the next four months."))
        return value

    def validate_estimated_units(self, value):
        if value <= 0:
            raise serializers.ValidationError(gettext("Must be greater than zero."))
        return value


class TransitionSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True, max_length=255)
    # Cancel / decline: why (Booking.CancelReason). Cancelling needs one.
    reason = serializers.ChoiceField(choices=Booking.CancelReason.choices, required=False, allow_blank=True)
    final_price = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, min_value=0)
    # Sent with "accept": where the professional is, so the customer sees them on the map.
    latitude = serializers.FloatField(required=False, allow_null=True, min_value=-90, max_value=90)
    longitude = serializers.FloatField(required=False, allow_null=True, min_value=-180, max_value=180)
    accuracy = serializers.FloatField(required=False, allow_null=True)


class DisputeSerializer(serializers.Serializer):
    """Report a problem: what kind of problem (required) and what happened (required, at least 10 characters)."""

    reason = serializers.ChoiceField(choices=Booking.DisputeReason.choices,
                                     error_messages={"required": "Choose what went wrong.",
                                                     "invalid_choice": "Choose what went wrong."})
    details = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    note = serializers.CharField(required=False, allow_blank=True, max_length=1000)  # older app versions

    def validate(self, attrs):
        from .services import DISPUTE_MIN_DETAILS

        details = " ".join((attrs.get("details") or attrs.get("note") or "").split())
        if len(details) < DISPUTE_MIN_DETAILS:
            raise serializers.ValidationError(
                {"details": gettext("Explain what happened (at least %(n)s characters).") % {"n": DISPUTE_MIN_DETAILS}})
        return {"reason": attrs["reason"], "details": details}


class PaymentSerializer(serializers.Serializer):
    payment_method = serializers.ChoiceField(choices=Booking.PaymentMethod.choices)


class QuoteSerializer(serializers.Serializer):
    worker = serializers.PrimaryKeyRelatedField(queryset=WorkerProfile.objects.filter(is_active=True))
    category = serializers.PrimaryKeyRelatedField(queryset=ServiceCategory.objects.filter(is_active=True),
                                                  required=False, allow_null=True)
    units = serializers.DecimalField(max_digits=6, decimal_places=2, required=False, default=Decimal("1"),
                                     min_value=Decimal("0.5"))


class LocationPingSerializer(serializers.Serializer):
    latitude = serializers.FloatField(min_value=-90, max_value=90)
    longitude = serializers.FloatField(min_value=-180, max_value=180)
    heading = serializers.FloatField(required=False, allow_null=True)
    speed = serializers.FloatField(required=False, allow_null=True)
    accuracy = serializers.FloatField(required=False, allow_null=True)
    # Driving or walking (from the directions screen), so the customer's arrival time fits how they travel.
    mode = serializers.ChoiceField(choices=Booking.TripMode.choices, required=False, allow_blank=True)


class BalanceMethodSerializer(serializers.Serializer):
    method = serializers.ChoiceField(choices=("cash", "chapa"))
