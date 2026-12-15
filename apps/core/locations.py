"""Set and keep map locations for professionals and agencies (see apps.core.geo for the sources)."""
from decimal import Decimal

from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone
from django.utils.translation import gettext
from rest_framework.exceptions import ValidationError

from .geo import Source, area_centre, spread, valid_point


def _dec(v):
    return Decimal(str(round(float(v), 6)))


def _area_point(obj, key):
    lat, lng = area_centre(getattr(obj, "sub_city", ""), getattr(obj, "city", ""))
    return spread(lat, lng, key)


def apply_location(obj, source, latitude=None, longitude=None, save=True):
    """Set obj.latitude/longitude from a source. obj is a WorkerProfile or an Agency."""
    is_worker = hasattr(obj, "agency_id")
    if source in (Source.GPS, Source.MAP):
        point = valid_point(latitude, longitude)
        if not point:
            raise ValidationError({"latitude": gettext("A valid latitude and longitude are required.")})
        lat, lng = point
    elif source == Source.AGENCY:
        agency = obj.agency if is_worker else None
        if not agency or agency.latitude is None:
            raise ValidationError({"location_source": gettext("Your agency has no location yet.")})
        lat, lng = float(agency.latitude), float(agency.longitude)
    elif source == Source.AREA:
        lat, lng = _area_point(obj, f"{'w' if is_worker else 'a'}{obj.pk}")
    else:
        raise ValidationError({"location_source": gettext("Unknown location source.")})
    obj.latitude, obj.longitude = _dec(lat), _dec(lng)
    obj.location_source = source
    obj.location_updated_at = timezone.now()
    if save:
        obj.save(update_fields=["latitude", "longitude", "location_source", "location_updated_at"])
    return obj


# ----- keep everyone on the map ------------------------------------------------
@receiver(pre_save, sender="workers.WorkerProfile")
def default_worker_location(sender, instance, **kwargs):
    """Professionals without a position get their agency's or their area's default."""
    if instance.latitude is not None and instance.location_source != Source.AREA:
        return
    if instance.location_source == Source.AREA and instance.latitude is not None and instance.pk:
        old = sender.objects.filter(pk=instance.pk).values("sub_city", "city").first()
        if old and (old["sub_city"], old["city"]) == (instance.sub_city, instance.city):
            return  # area unchanged, keep the current spread position
    agency = instance.agency if instance.agency_id else None
    if instance.latitude is None and agency and agency.latitude is not None:
        instance.latitude, instance.longitude = agency.latitude, agency.longitude
        instance.location_source = Source.AGENCY
    else:
        lat, lng = _area_point(instance, f"w{instance.pk or instance.user_id}")
        instance.latitude, instance.longitude = _dec(lat), _dec(lng)
        instance.location_source = Source.AREA


@receiver(pre_save, sender="agencies.Agency")
def default_agency_location(sender, instance, **kwargs):
    if instance.latitude is None:
        lat, lng = _area_point(instance, f"a{instance.pk or instance.owner_id}")
        instance.latitude, instance.longitude = _dec(lat), _dec(lng)
        instance.location_source = Source.AREA


@receiver(post_save, sender="agencies.Agency")
def follow_agency_location(sender, instance, **kwargs):
    """Professionals who chose 'use my agency's location' move with the agency."""
    from apps.workers.models import WorkerProfile

    WorkerProfile.objects.filter(agency=instance, location_source=Source.AGENCY).exclude(
        latitude=instance.latitude, longitude=instance.longitude,
    ).update(latitude=instance.latitude, longitude=instance.longitude, location_updated_at=timezone.now())
