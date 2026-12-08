from rest_framework import serializers

from .models import Banner


class BannerSerializer(serializers.ModelSerializer):
    class Meta:
        model = Banner
        fields = ("id", "title", "title_am", "subtitle", "subtitle_am", "cta_label", "cta_label_am", "image", "icon",
                  "theme", "link_type", "link_value")
