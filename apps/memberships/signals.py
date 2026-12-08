from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Subscription


@receiver(post_save, sender=Subscription)
def refresh_ranking_on_membership_change(sender, instance, **kwargs):
    """Membership affects featured status and ranking boost."""
    profile = getattr(instance.user, "worker_profile", None)
    if profile:
        from apps.workers.services import refresh_worker_stats

        refresh_worker_stats(profile)
