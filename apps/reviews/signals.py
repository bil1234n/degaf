from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from apps.workers.services import refresh_worker_stats

from .models import Review


@receiver(post_save, sender=Review)
@receiver(post_delete, sender=Review)
def update_worker_rating(sender, instance, **kwargs):
    refresh_worker_stats(instance.worker)
