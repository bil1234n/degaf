from rest_framework import serializers

from .geo import Source


class SetLocationSerializer(serializers.Serializer):
    """How a professional or agency sets its map position."""

    source = serializers.ChoiceField(choices=Source.CHOICES)
    latitude = serializers.FloatField(required=False, min_value=-90, max_value=90)
    longitude = serializers.FloatField(required=False, min_value=-180, max_value=180)
