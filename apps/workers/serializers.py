from django.utils.translation import gettext
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.accounts.serializers import PublicUserSerializer
from apps.memberships.models import active_plan_for

from .models import Credential, FavoriteWorker, PortfolioItem, ServiceCategory, WorkerProfile


class ServiceCategorySerializer(serializers.ModelSerializer):
    worker_count = serializers.IntegerField(read_only=True, required=False)
    starting_price = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True, required=False)

    class Meta:
        model = ServiceCategory
        fields = ("id", "name", "name_am", "name_om", "name_ar", "slug", "description", "icon", "color", "image",
                  "worker_count", "starting_price")

    def to_representation(self, category):
        data = super().to_representation(category)
        if category.description:  # built-in descriptions are translated into the app's language
            data["description"] = gettext(category.description)
        return data


class CredentialSerializer(serializers.ModelSerializer):
    class Meta:
        model = Credential
        fields = (
            "id", "credential_type", "title", "institution", "field_of_study", "year_obtained",
            "expires_on", "document", "status", "rejection_reason", "created_at",
        )
        read_only_fields = ("status", "rejection_reason")
        extra_kwargs = {"document": {"write_only": True, "required": False}}


class PublicCredentialSerializer(serializers.ModelSerializer):
    """Credentials as shown to customers: no documents, only verified state."""

    class Meta:
        model = Credential
        fields = ("id", "credential_type", "title", "institution", "field_of_study", "year_obtained", "status")


class PortfolioItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = PortfolioItem
        fields = ("id", "title", "description", "image", "category", "completed_on", "created_at")


class AgencyMiniSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    agency_type = serializers.CharField()
    is_verified = serializers.BooleanField()
    logo = serializers.ImageField()


class WorkerListSerializer(serializers.ModelSerializer):
    user = PublicUserSerializer(read_only=True)
    primary_category = ServiceCategorySerializer(read_only=True)
    agency = AgencyMiniSerializer(read_only=True)
    is_verified = serializers.BooleanField(read_only=True)
    level = serializers.CharField(read_only=True)

    class Meta:
        model = WorkerProfile
        fields = (
            "id", "user", "headline", "primary_category", "qualification_level", "years_of_experience",
            "employment_type", "agency", "rate", "price_unit", "city", "sub_city", "is_available",
            "is_verified", "is_featured", "average_rating", "total_reviews", "completed_jobs",
            "success_rate", "level", "latitude", "longitude", "distance_km", "location_source", "presence",
        )

    distance_km = serializers.SerializerMethodField()
    presence = serializers.SerializerMethodField()

    def get_presence(self, obj) -> dict:
        """online · busy · away (with last_seen_at) · offline (not taking jobs)."""
        from .services import presence_of

        return presence_of(obj, busy=getattr(obj, "is_busy", False))
    latitude = serializers.SerializerMethodField()
    longitude = serializers.SerializerMethodField()

    @staticmethod
    def _approx(value):
        # About 100 m precision: enough for the map, without exposing an exact address.
        return round(float(value), 3) if value is not None else None

    def get_latitude(self, obj) -> float | None:
        return self._approx(obj.latitude)

    def get_longitude(self, obj) -> float | None:
        return self._approx(obj.longitude)

    def get_distance_km(self, obj) -> float | None:
        d = getattr(obj, "distance_km", None)
        return round(d, 1) if d is not None else None


class WorkerDetailSerializer(WorkerListSerializer):
    categories = ServiceCategorySerializer(many=True, read_only=True)
    credentials = serializers.SerializerMethodField()
    portfolio = PortfolioItemSerializer(many=True, read_only=True)
    membership_tier = serializers.SerializerMethodField()
    is_favorite = serializers.SerializerMethodField()
    qualification_label = serializers.CharField(source="get_qualification_level_display", read_only=True)

    class Meta(WorkerListSerializer.Meta):
        fields = WorkerListSerializer.Meta.fields + (
            "bio", "categories", "skills", "languages", "qualification_label", "service_radius_km",
            "availability_note", "verification_status", "total_bookings", "cancelled_jobs",
            "profile_views", "credentials", "portfolio", "membership_tier", "is_favorite", "created_at",
        )

    @extend_schema_field(PublicCredentialSerializer(many=True))
    def get_credentials(self, obj):
        qs = obj.credentials.exclude(status=Credential.Status.REJECTED)
        return PublicCredentialSerializer(qs, many=True).data

    def get_membership_tier(self, obj) -> str:
        plan = active_plan_for(obj.user)
        return plan.tier if plan else "free"

    def get_is_favorite(self, obj) -> bool:
        request = self.context.get("request")
        if not request or not request.user.is_authenticated:
            return False
        return FavoriteWorker.objects.filter(customer=request.user, worker=obj).exists()


class WorkerProfileUpdateSerializer(serializers.ModelSerializer):
    """Used by a worker to edit their own profile."""

    categories = serializers.PrimaryKeyRelatedField(
        queryset=ServiceCategory.objects.filter(is_active=True), many=True, required=False
    )

    class Meta:
        model = WorkerProfile
        fields = (
            "headline", "bio", "primary_category", "categories", "skills", "languages",
            "qualification_level", "years_of_experience", "rate", "price_unit", "city", "sub_city",
            "service_radius_km", "is_available", "availability_note", "id_document", "latitude", "longitude",
        )
        extra_kwargs = {"id_document": {"write_only": True, "required": False}}

    def validate(self, attrs):
        categories = attrs.get("categories")
        if categories is not None:
            plan = active_plan_for(self.instance.user)
            limit = plan.max_categories if plan else 1
            if limit and len(categories) > limit:
                raise serializers.ValidationError(
                    {"categories": gettext("Your plan allows %(n)s service categories. Upgrade your membership to "
                                           "list more.") % {"n": limit}}
                )
        primary = attrs.get("primary_category")
        if primary and categories is not None and primary not in categories:
            attrs["categories"] = [primary, *categories]
        return attrs

    def update(self, instance, validated):
        instance = super().update(instance, validated)
        if instance.primary_category_id and not instance.categories.filter(pk=instance.primary_category_id).exists():
            instance.categories.add(instance.primary_category)
        if "id_document" in validated and instance.verification_status == WorkerProfile.Verification.UNVERIFIED:
            instance.verification_status = WorkerProfile.Verification.PENDING
            instance.save(update_fields=["verification_status"])
        return instance


class FavoriteSerializer(serializers.ModelSerializer):
    worker = WorkerListSerializer(read_only=True)

    class Meta:
        model = FavoriteWorker
        fields = ("id", "worker", "created_at")
