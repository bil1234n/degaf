from rest_framework import serializers

from .models import Banner


class BannerSerializer(serializers.ModelSerializer):
    class Meta:
        model = Banner
        fields = ("id", "title", "title_am", "title_om", "title_ar", "subtitle", "subtitle_am", "subtitle_om",
                  "subtitle_ar", "cta_label", "cta_label_am", "cta_label_om", "cta_label_ar", "image", "icon",
                  "theme", "link_type", "link_value")
