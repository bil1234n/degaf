from rest_framework import serializers
from django.utils.translation import gettext

from .models import MembershipPlan, Subscription


class MembershipPlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = MembershipPlan
        fields = (
            "id", "name", "slug", "tier", "audience", "tagline", "price_monthly", "price_yearly",
            "commission_percent", "max_active_bookings", "max_categories", "max_workers",
            "priority_boost", "featured_listing", "verified_badge", "analytics", "features",
        )

    def to_representation(self, plan):
        """Plan names, taglines and features in the app's language (built-in texts are translated; a text staff
        changed in the console is shown as written)."""
        data = super().to_representation(plan)
        data["name"] = gettext(plan.name) if plan.name else ""
        data["tagline"] = gettext(plan.tagline) if plan.tagline else ""
        data["features"] = [gettext(f) if isinstance(f, str) and f else f for f in (plan.features or [])]
        return data


class SubscriptionSerializer(serializers.ModelSerializer):
    plan = MembershipPlanSerializer(read_only=True)
    is_current = serializers.BooleanField(read_only=True)

    class Meta:
        model = Subscription
        fields = (
            "id", "plan", "billing_cycle", "status", "amount", "payment_method", "payment_reference",
            "started_at", "expires_at", "auto_renew", "is_current", "created_at",
        )


class SubscribeSerializer(serializers.Serializer):
    plan = serializers.PrimaryKeyRelatedField(queryset=MembershipPlan.objects.filter(is_active=True))
    billing_cycle = serializers.ChoiceField(choices=Subscription.Cycle.choices, default=Subscription.Cycle.MONTHLY)
    payment_method = serializers.ChoiceField(
        choices=["chapa", "telebirr", "cbe_birr", "bank_transfer"], required=False, default="chapa"
    )

    def validate(self, attrs):
        user = self.context["request"].user
        plan = attrs["plan"]
        expected = MembershipPlan.Audience.AGENCY if user.is_agency else MembershipPlan.Audience.WORKER
        if not (user.is_worker or user.is_agency):
            raise serializers.ValidationError(gettext("Memberships are available to workers and agencies only."))
        if plan.audience != expected:
            raise serializers.ValidationError({"plan": gettext("This plan is not available for your account type.")})
        return attrs


class ConfirmPaymentSerializer(serializers.Serializer):
    payment_reference = serializers.CharField()
    transaction_id = serializers.CharField(required=False, allow_blank=True)
