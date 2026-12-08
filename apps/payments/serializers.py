from rest_framework import serializers

from .models import Payment


class PaymentSerializer(serializers.ModelSerializer):
    description = serializers.CharField(read_only=True)

    class Meta:
        model = Payment
        fields = ("id", "tx_ref", "purpose", "booking", "subscription", "amount", "currency", "status",
                  "checkout_url", "method", "description", "failure_reason", "paid_at", "created_at")
        read_only_fields = fields


class CheckoutSerializer(serializers.Serializer):
    from_app = serializers.BooleanField(default=True, help_text="True when called from the mobile app")
