"""Payout accounts: where the rest of a job price paid online is sent (Chapa split payments)."""
from django.utils.translation import gettext
import re

from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from . import chapa

FIELDS = ("payout_bank_code", "payout_bank_name", "payout_account_name", "payout_account_number")


class PayoutSerializer(serializers.Serializer):
    bank_code = serializers.CharField(max_length=20, required=False, allow_blank=True)
    bank_name = serializers.CharField(max_length=80)
    account_name = serializers.CharField(max_length=120)
    account_number = serializers.CharField(max_length=40)

    def validate_account_number(self, value):
        digits = re.sub(r"[\s-]", "", value)
        if not re.fullmatch(r"\d{6,20}", digits):
            raise serializers.ValidationError(gettext("Enter the account or wallet number using digits only."))
        return digits


def payout_data(obj):
    return {
        "bank_code": obj.payout_bank_code, "bank_name": obj.payout_bank_name,
        "account_name": obj.payout_account_name, "account_number": obj.payout_account_number,
        "split_ready": bool(obj.chapa_subaccount_id), "chapa_configured": chapa.is_configured(),
    }


def save_payout(obj, data, business_name):
    """Save the account; with Chapa keys, register it as a subaccount so online payments go straight to it."""
    new = {
        "payout_bank_code": data.get("bank_code", ""), "payout_bank_name": data["bank_name"],
        "payout_account_name": data["account_name"], "payout_account_number": data["account_number"],
    }
    changed = any(getattr(obj, k) != v for k, v in new.items())
    for key, value in new.items():
        setattr(obj, key, value)
    if changed:
        obj.chapa_subaccount_id = ""
    if chapa.is_configured() and obj.payout_bank_code and not obj.chapa_subaccount_id:
        try:
            obj.chapa_subaccount_id = chapa.create_subaccount(
                business_name=business_name, account_name=obj.payout_account_name,
                bank_code=obj.payout_bank_code, account_number=obj.payout_account_number)
        except chapa.ChapaError as exc:
            raise ValidationError({"account_number": [str(exc)]}) from exc
    obj.save(update_fields=[*FIELDS, "chapa_subaccount_id", "updated_at"])
    return obj
