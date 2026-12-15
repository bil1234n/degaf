import re
from django.utils.translation import gettext

from rest_framework import serializers

from . import receipts
from .models import ManualPayment, Payment, PaymentAccount, Provider


class PaymentSerializer(serializers.ModelSerializer):
    description = serializers.CharField(read_only=True)

    class Meta:
        model = Payment
        fields = ("id", "tx_ref", "purpose", "booking", "subscription", "amount", "currency", "status",
                  "checkout_url", "method", "description", "failure_reason", "paid_at", "created_at")
        read_only_fields = fields


class CheckoutSerializer(serializers.Serializer):
    from_app = serializers.BooleanField(default=True, help_text="True when called from the mobile app")


# --------------------------------------------------------------------------- manual payments
WALLETS = ("telebirr", "cbebirr", "mpesa")


def proof_options(provider):
    """Which kinds of proof the bank check can use for this bank / wallet (the app shows matching hints)."""
    info = receipts.PROVIDERS.get(provider, receipts.PROVIDERS["other"])
    return {"reference": info["by_reference"], "link": bool(info["hosts"]), "image": True, "pdf": True}


class PaymentAccountSerializer(serializers.ModelSerializer):
    label = serializers.CharField(read_only=True)
    provider_label = serializers.CharField(source="get_provider_display", read_only=True)
    proof = serializers.SerializerMethodField()

    class Meta:
        model = PaymentAccount
        fields = ("id", "provider", "provider_label", "label", "bank_name", "account_name", "account_number",
                  "instructions", "is_active", "sort_order", "proof")
        read_only_fields = ("id", "provider_label", "label", "proof")

    def get_proof(self, obj) -> dict:
        return proof_options(obj.provider)

    def validate_account_number(self, value):
        number = re.sub(r"[\s-]", "", value or "")
        if not re.fullmatch(r"\+?\d{6,20}", number):
            raise serializers.ValidationError(gettext("Use digits only (account number, or phone number for a wallet)."))
        return number.lstrip("+")

    def validate(self, attrs):
        provider = attrs.get("provider", getattr(self.instance, "provider", ""))
        number = attrs.get("account_number", getattr(self.instance, "account_number", ""))
        if provider == Provider.OTHER and not (attrs.get("bank_name") or getattr(self.instance, "bank_name", "")):
            raise serializers.ValidationError({"bank_name": gettext("Enter the bank's name.")})
        if provider in WALLETS and not re.fullmatch(r"(251|0)?[79]\d{8}", number or ""):
            raise serializers.ValidationError({"account_number": gettext("Enter the wallet's phone number, e.g. 0911223344.")})
        return attrs


class ManualPaymentSerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    payer_name = serializers.CharField(source="payer.full_name", read_only=True)
    payee = serializers.SerializerMethodField()
    payee_name = serializers.SerializerMethodField()
    receipt_file_url = serializers.SerializerMethodField()
    can_confirm = serializers.SerializerMethodField()
    is_open = serializers.BooleanField(read_only=True)
    booking_reference = serializers.CharField(source="booking.reference", read_only=True, default="")

    class Meta:
        model = ManualPayment
        fields = ("id", "purpose", "booking", "booking_reference", "subscription", "status", "status_label",
                  "is_open", "amount", "provider", "account_label", "account_name", "account_number", "reference",
                  "receipt_url", "receipt_file_url", "file_kind", "note", "checks", "failure_reason",
                  "verified_amount", "verified_sender", "verified_receiver", "verified_receiver_account",
                  "verified_reference", "verified_paid_at", "payer_name", "payee", "payee_name", "can_confirm",
                  "rejection_reason", "receiver_confirmed_at", "created_at")
        read_only_fields = fields

    def get_payee(self, obj) -> str:
        return "degaf" if obj.payee_id is None else "professional"

    def get_payee_name(self, obj) -> str:
        return "Degaf" if obj.payee_id is None else obj.payee.full_name

    def get_receipt_file_url(self, obj) -> str:
        if not obj.receipt_file:
            return ""
        url = obj.receipt_file.url
        request = self.context.get("request")
        return request.build_absolute_uri(url) if request and url.startswith("/") else url

    def get_can_confirm(self, obj) -> bool:
        request = self.context.get("request")
        user = getattr(request, "user", None)
        return bool(user and user.is_authenticated and obj.status in (ManualPayment.Status.VERIFIED,
                    ManualPayment.Status.REVIEW, ManualPayment.Status.FAILED)
                    and obj.payee_id is not None and obj.payee_id == user.id)


class ManualPaymentSubmitSerializer(serializers.Serializer):
    purpose = serializers.ChoiceField(choices=Payment.Purpose.choices)
    booking = serializers.IntegerField(required=False)
    subscription = serializers.IntegerField(required=False)
    account = serializers.IntegerField()
    proof = serializers.CharField(required=False, allow_blank=True, max_length=1000,
                                  help_text="Reference number, receipt link or the whole SMS")
    receipt_url = serializers.CharField(required=False, allow_blank=True, max_length=500)
    file = serializers.FileField(required=False, help_text="Screenshot (JPG/PNG) or PDF receipt")
    note = serializers.CharField(required=False, allow_blank=True, max_length=255)


class ManualOptionsSerializer(serializers.Serializer):
    enabled = serializers.BooleanField()
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    payee = serializers.CharField()
    payee_name = serializers.CharField()
    accounts = PaymentAccountSerializer(many=True)
    verification = serializers.BooleanField()
    open_payment = ManualPaymentSerializer(allow_null=True)

