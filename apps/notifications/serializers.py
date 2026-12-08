from rest_framework import serializers

from .models import Notification
from .services import link_for


class NotificationSerializer(serializers.ModelSerializer):
    # The app screen to open when the notification is tapped ("" when there is no page).
    link = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = ("id", "kind", "title", "body", "data", "link", "is_read", "created_at")
        read_only_fields = fields

    def get_link(self, obj) -> str:
        return link_for(obj.kind, obj.data, obj.recipient)
