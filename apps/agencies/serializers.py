from rest_framework import serializers

from apps.accounts.serializers import PublicUserSerializer

from .models import Agency, AgencyInvitation


class AgencyListSerializer(serializers.ModelSerializer):
    worker_count = serializers.IntegerField(read_only=True)
    is_verified = serializers.BooleanField(read_only=True)

    class Meta:
        model = Agency
        fields = (
            "id", "name", "slug", "agency_type", "logo", "city", "average_rating", "total_reviews",
            "completed_jobs", "is_verified", "worker_count",
        )


class _ApproxLocation(serializers.Serializer):
    latitude = serializers.SerializerMethodField()
    longitude = serializers.SerializerMethodField()
    distance_km = serializers.SerializerMethodField()

    def get_latitude(self, obj) -> float | None:
        return round(float(obj.latitude), 4) if obj.latitude is not None else None

    def get_longitude(self, obj) -> float | None:
        return round(float(obj.longitude), 4) if obj.longitude is not None else None

    def get_distance_km(self, obj) -> float | None:
        d = getattr(obj, "distance_km", None)
        return round(d, 1) if d is not None else None


class AgencyMapSerializer(_ApproxLocation, serializers.ModelSerializer):
    """Agency pin on the NearBy map."""

    worker_count = serializers.IntegerField(read_only=True)
    is_verified = serializers.BooleanField(read_only=True)

    class Meta:
        model = Agency
        fields = ("id", "name", "agency_type", "logo", "city", "sub_city", "address", "average_rating", "total_reviews",
                  "completed_jobs", "is_verified", "worker_count", "phone", "latitude", "longitude", "distance_km",
                  "location_source")


class AgencySerializer(serializers.ModelSerializer):
    owner = PublicUserSerializer(read_only=True)
    worker_count = serializers.IntegerField(read_only=True)
    is_verified = serializers.BooleanField(read_only=True)
    # Numbers, not strings: apps do maths on them (maps, distances).
    latitude = serializers.FloatField(read_only=True)
    longitude = serializers.FloatField(read_only=True)

    class Meta:
        model = Agency
        fields = (
            "id", "owner", "name", "slug", "agency_type", "logo", "cover_image", "description",
            "founded_year", "license_number", "tin_number", "license_document", "verification_status",
            "is_verified", "verified_at", "phone", "email", "website", "city", "sub_city", "address",
            "latitude", "longitude", "location_source",
            "average_rating", "total_reviews", "completed_jobs", "worker_count", "created_at",
        )
        read_only_fields = (
            "slug", "verification_status", "verified_at", "average_rating", "total_reviews", "completed_jobs",
            "latitude", "longitude", "location_source",
        )
        extra_kwargs = {
            "license_document": {"write_only": True},
            "tin_number": {"write_only": True},
        }


class AgencyInvitationSerializer(serializers.ModelSerializer):
    agency_name = serializers.CharField(source="agency.name", read_only=True)
    worker_name = serializers.CharField(source="worker.user.full_name", read_only=True)

    class Meta:
        model = AgencyInvitation
        fields = (
            "id", "agency", "agency_name", "worker", "worker_name", "direction", "status", "message",
            "responded_at", "created_at",
        )
        read_only_fields = ("direction", "status", "responded_at")


class InviteSerializer(serializers.Serializer):
    worker = serializers.IntegerField(help_text="WorkerProfile id")
    message = serializers.CharField(required=False, allow_blank=True, max_length=255)


class WorkerOwnerSerializer(serializers.Serializer):
    user = PublicUserSerializer()
