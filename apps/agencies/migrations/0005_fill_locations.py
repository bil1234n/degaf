from decimal import Decimal

from django.db import migrations


def fill(apps, schema_editor):
    from apps.core.geo import SUB_CITY_CENTRES, area_centre, spread

    Agency = apps.get_model("agencies", "Agency")
    WorkerProfile = apps.get_model("workers", "WorkerProfile")
    for a in Agency.objects.filter(latitude__isnull=True):
        if not a.sub_city:
            head = (a.address or "").split(",")[0].strip()
            if head in SUB_CITY_CENTRES:
                a.sub_city = head
        lat, lng = spread(*area_centre(a.sub_city, a.city), f"a{a.pk}")
        a.latitude, a.longitude, a.location_source = Decimal(str(lat)), Decimal(str(lng)), "area"
        a.save(update_fields=["sub_city", "latitude", "longitude", "location_source"])
    for w in WorkerProfile.objects.filter(latitude__isnull=True):
        agency = Agency.objects.filter(pk=w.agency_id).first() if w.agency_id else None
        if agency and agency.latitude is not None:
            w.latitude, w.longitude, w.location_source = agency.latitude, agency.longitude, "agency"
        else:
            lat, lng = spread(*area_centre(w.sub_city, w.city), f"w{w.pk}")
            w.latitude, w.longitude, w.location_source = Decimal(str(lat)), Decimal(str(lng)), "area"
        w.save(update_fields=["latitude", "longitude", "location_source"])


class Migration(migrations.Migration):
    dependencies = [
        ("agencies", "0004_agency_latitude_agency_location_source_and_more"),
        ("workers", "0004_workerprofile_location_source_and_more"),
    ]
    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
