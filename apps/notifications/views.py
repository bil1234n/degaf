from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from .models import Notification
from .serializers import NotificationSerializer


class NotificationViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.DestroyModelMixin,
                          viewsets.GenericViewSet):
    """The signed-in person's Inbox.

    GET  /notifications/?is_read=false      list (newest first; filter unread)
    GET  /notifications/unread-count/       {"unread": 3}
    POST /notifications/{id}/read/          mark one read  (…/unread/ to mark it unread again)
    POST /notifications/read-all/           mark everything read
    DELETE /notifications/{id}/             remove one;  POST /notifications/clear-read/ removes all read ones
    """

    serializer_class = NotificationSerializer
    permission_classes = (permissions.IsAuthenticated,)
    filterset_fields = ("kind", "is_read")

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Notification.objects.none()
        return Notification.objects.filter(recipient=self.request.user).select_related("recipient")

    @action(detail=False, methods=["get"], url_path="unread-count")
    def unread_count(self, request):
        latest = self.get_queryset().values_list("id", flat=True).first()
        return Response({"unread": self.get_queryset().filter(is_read=False).count(), "latest_id": latest})

    def _set_read(self, value):
        notification = self.get_object()
        if notification.is_read != value:
            notification.is_read = value
            notification.save(update_fields=["is_read", "updated_at"])
        return Response(NotificationSerializer(notification).data)

    @action(detail=True, methods=["post"], url_path="read")
    def mark_read(self, request, pk=None):
        return self._set_read(True)

    @action(detail=True, methods=["post"], url_path="unread")
    def mark_unread(self, request, pk=None):
        return self._set_read(False)

    @action(detail=False, methods=["post"], url_path="read-all")
    def mark_all_read(self, request):
        updated = self.get_queryset().filter(is_read=False).update(is_read=True)
        return Response({"updated": updated})

    @action(detail=False, methods=["post"], url_path="clear-read")
    def clear_read(self, request):
        deleted, _ = self.get_queryset().filter(is_read=True).delete()
        return Response({"deleted": deleted}, status=status.HTTP_200_OK)
