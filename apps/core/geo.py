"""Location helpers shared by professionals and agencies.

Every professional and agency gets a map position from one of four sources:
  gps    – the phone's current location (set from the app)
  map    – a pin placed on the map (app or console)
  agency – a professional who works for an agency can use the agency's address
  area   – default: the centre of their sub-city / city, slightly spread so pins don't overlap
"""
import hashlib

from django.db.models import FloatField, Value
from django.db.models.functions import ACos, Cast, Cos, Least, Radians, Sin

# Approximate centres of Addis Ababa sub-cities.
SUB_CITY_CENTRES = {
    "Bole": (8.9950, 38.7880), "Yeka": (9.0450, 38.8050), "Kirkos": (9.0080, 38.7550), "Arada": (9.0340, 38.7520),
    "Lideta": (9.0120, 38.7350), "Kolfe Keranio": (9.0150, 38.6950), "Nifas Silk-Lafto": (8.9600, 38.7300),
    "Gullele": (9.0600, 38.7350), "Akaky Kaliti": (8.8900, 38.7800), "Addis Ketema": (9.0330, 38.7350),
    "Lemi Kura": (9.0100, 38.8600),
}
# Main Ethiopian cities (used when there is no sub-city).
CITY_CENTRES = {
    "Addis Ababa": (9.0108, 38.7613), "Adama": (8.5400, 39.2700), "Hawassa": (7.0620, 38.4760),
    "Bahir Dar": (11.5940, 37.3900), "Mekelle": (13.4967, 39.4753), "Dire Dawa": (9.6009, 41.8501),
    "Gondar": (12.6030, 37.4521), "Jimma": (7.6739, 36.8344), "Dessie": (11.1333, 39.6333),
    "Bishoftu": (8.7525, 38.9785), "Harar": (9.3126, 42.1227), "Arba Minch": (6.0333, 37.5500),
}
DEFAULT_CENTRE = CITY_CENTRES["Addis Ababa"]


class Source:
    GPS = "gps"
    MAP = "map"
    AGENCY = "agency"
    AREA = "area"
    CHOICES = [(GPS, "Current location"), (MAP, "Pinned on map"), (AGENCY, "Agency location"), (AREA, "Area default")]


def area_centre(sub_city="", city=""):
    for name, centre in SUB_CITY_CENTRES.items():
        if sub_city and sub_city.strip().lower() == name.lower():
            return centre
    for name, centre in CITY_CENTRES.items():
        if city and city.strip().lower() == name.lower():
            return centre
    return DEFAULT_CENTRE


def spread(lat, lng, key, metres=450):
    """Deterministic small offset so many 'area default' pins in one sub-city don't sit on top of each other."""
    digest = hashlib.md5(str(key).encode()).digest()
    dx = (digest[0] / 255 - 0.5) * 2 * metres / 111_000
    dy = (digest[1] / 255 - 0.5) * 2 * metres / 111_000
    return round(lat + dy, 6), round(lng + dx, 6)


def valid_point(lat, lng):
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return None
    if -90 <= lat <= 90 and -180 <= lng <= 180 and not (lat == 0 and lng == 0):
        return lat, lng
    return None


def with_distance(qs, lat, lng, lat_field="latitude", lng_field="longitude"):
    """Annotate distance_km (haversine) from the given point; None when there is no point."""
    if lat is None or lng is None:
        return qs.annotate(distance_km=Value(None, output_field=FloatField()))
    wlat = Radians(Cast(lat_field, FloatField()))
    wlng = Radians(Cast(lng_field, FloatField()))
    plat, plng = Radians(Value(lat)), Radians(Value(lng))
    cos_angle = Cos(plat) * Cos(wlat) * Cos(wlng - plng) + Sin(plat) * Sin(wlat)
    return qs.annotate(distance_km=Value(6371.0) * ACos(Least(Value(1.0), cos_angle)))


def _km(a, b):
    from math import asin, cos, radians, sin, sqrt

    dlat, dlng = radians(b[0] - a[0]), radians(b[1] - a[1])
    h = sin(dlat / 2) ** 2 + cos(radians(a[0])) * cos(radians(b[0])) * sin(dlng / 2) ** 2
    return 6371 * 2 * asin(sqrt(h))


def nearest_area(lat, lng):
    """A human name for a point without revealing it: 'Bole, Addis Ababa', 'Adama', or ''."""
    point = valid_point(lat, lng)
    if not point:
        return ""
    name, centre = min(SUB_CITY_CENTRES.items(), key=lambda kv: _km(point, kv[1]))
    if _km(point, centre) <= 7:
        return f"{name}, Addis Ababa"
    name, centre = min(CITY_CENTRES.items(), key=lambda kv: _km(point, kv[1]))
    return name if _km(point, centre) <= 30 else ""


def request_point(request):
    p = valid_point(request.query_params.get("lat"), request.query_params.get("lng"))
    return p if p else (None, None)
