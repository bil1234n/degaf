"""Road routes for in-app directions and live arrival times.

Two free routing engines are asked at the same time and the best answer is kept:
  * OSRM (FOSSGIS: routing.openstreetmap.de, one server for cars and one for walking), with alternative routes;
  * Valhalla (FOSSGIS: valhalla1.openstreetmap.de), "auto" for driving and "pedestrian" for walking.

Choosing the route
  * Walking takes the shortest way: walking time depends on distance, not on road speeds.
  * Driving weighs time AND distance. Map data assumes empty roads, so a long detour on a "fast" road
    is rarely quicker in city traffic than the direct streets; a much shorter route that is only a little
    slower on paper wins.
  * While driving, the direction the car is heading is sent, so the route doesn't start with a U-turn.

Arrival times
  * Driving: the engine's time × a traffic factor (ROUTING_CAR_TRAFFIC_FACTOR, 1.3 by default), kept
    between 8 and 60 km/h on average.
  * Walking: a normal walking pace (ROUTING_WALK_SPEED_KMH, 4.8 km/h by default).
  So walking and driving always give clearly different times.

If no engine answers, a straight-line estimate is returned (marked "estimate") so the app never breaks.
The public servers allow about one request per second and promise no uptime: for production run your
own OSRM/Valhalla with the Ethiopia map and set ROUTING_URL_CAR, ROUTING_URL_FOOT and ROUTING_URL_VALHALLA.
"""
import json
import logging
import math
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as wait_for
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

MODES = ("car", "foot")
FALLBACK_KMH = {"car": 22.0, "foot": 4.8}  # city averages for the straight-line estimate
DETOUR = {"car": 1.4, "foot": 1.25}  # roads are rarely straight
DRIVE_KMH = (8.0, 60.0)  # believable average driving speed in town
WALK_KMH = (3.0, 6.5)  # believable walking pace
TIME_WEIGHT = 0.55  # driving: how much time counts against distance when choosing a route
SAME_ROUTE = 0.06  # routes this close in length that follow the same streets are one route
CACHE_SECONDS = 120
PUBLIC_HOSTS = ("openstreetmap.de", "project-osrm.org")  # shared servers: one request per second

_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="routing")

# Valhalla manoeuvre types → the OSRM-style (type, modifier) the app turns into instructions.
VALHALLA_TYPES = {
    1: ("depart", ""), 2: ("depart", "right"), 3: ("depart", "left"),
    4: ("arrive", ""), 5: ("arrive", "right"), 6: ("arrive", "left"),
    7: ("new name", "straight"), 8: ("continue", "straight"),
    9: ("turn", "slight right"), 10: ("turn", "right"), 11: ("turn", "sharp right"),
    12: ("turn", "uturn"), 13: ("turn", "uturn"),
    14: ("turn", "sharp left"), 15: ("turn", "left"), 16: ("turn", "slight left"),
    17: ("on ramp", "straight"), 18: ("on ramp", "right"), 19: ("on ramp", "left"),
    20: ("off ramp", "right"), 21: ("off ramp", "left"),
    22: ("fork", "straight"), 23: ("fork", "right"), 24: ("fork", "left"),
    25: ("merge", ""), 37: ("merge", "right"), 38: ("merge", "left"),
    26: ("roundabout", ""), 27: ("exit roundabout", ""),
    28: ("notification", ""), 29: ("notification", ""),
}


def normalise_mode(mode):
    return "foot" if str(mode or "").lower() in ("foot", "walk", "walking", "pedestrian") else "car"


def _cfg(key, default=None):
    return settings.ROUTING.get(key, default)


def haversine_km(lat1, lng1, lat2, lng2):
    r = math.pi / 180
    a = math.sin((lat2 - lat1) * r / 2) ** 2 + math.cos(lat1 * r) * math.cos(lat2 * r) * math.sin((lng2 - lng1) * r / 2) ** 2
    return 12742 * math.asin(math.sqrt(a))


def walk_kmh():
    return float(_cfg("WALK_SPEED_KMH", 4.8) or 4.8)


def traffic_factor():
    return float(_cfg("CAR_TRAFFIC_FACTOR", 1.3) or 1.0)


def realistic_seconds(distance_m, engine_seconds, mode):
    """Arrival time for a route: engine time adjusted for city traffic (driving) or walking pace (walking)."""
    distance_m = max(float(distance_m or 0), 0.0)
    if mode == "foot":
        pace = distance_m / (walk_kmh() / 3.6)
        seconds = max(float(engine_seconds or 0), pace)
        low, high = WALK_KMH
    else:
        seconds = float(engine_seconds or 0) * traffic_factor() or distance_m / (FALLBACK_KMH["car"] / 3.6)
        low, high = DRIVE_KMH
    fastest, slowest = distance_m / (high / 3.6), distance_m / (low / 3.6)
    return round(min(max(seconds, fastest), slowest))


def _straight(start, end, mode):
    mode = normalise_mode(mode)
    km = haversine_km(*start, *end) * DETOUR[mode]
    seconds = round(km / FALLBACK_KMH[mode] * 3600)
    return {
        "mode": mode, "source": "estimate", "distance_m": round(km * 1000), "duration_s": seconds,
        "geometry": [[start[1], start[0]], [end[1], end[0]]], "summary": "", "alternatives": [],
        "steps": [
            {"type": "depart", "modifier": "", "exit": None, "name": "", "ref": "", "distance_m": round(km * 1000),
             "duration_s": seconds, "location": [start[1], start[0]]},
            {"type": "arrive", "modifier": "", "exit": None, "name": "", "ref": "", "distance_m": 0, "duration_s": 0,
             "location": [end[1], end[0]]},
        ],
    }


# --------------------------------------------------------------------------- HTTP
def _host(url):
    return urlparse(url).netloc


def _take_slot(host, wait=True):
    """Shared public servers allow one request per second: wait briefly for our turn (or not at all)."""
    if not host.endswith(PUBLIC_HOSTS):
        return True
    for _ in range(10 if wait else 1):
        if cache.add(f"routing:slot:{host}", 1, 1):
            return True
        if wait:
            time.sleep(0.2)
    return False


def _get_json(url, params, timeout, wait):
    """GET a routing server; None when it is down, busy or answers nonsense (it is then left alone for a minute)."""
    host = _host(url)
    down_key = f"routing:down:{host}"
    if cache.get(down_key) or not _take_slot(host, wait):
        return None
    try:
        response = requests.get(url, params=params, headers={"User-Agent": _cfg("USER_AGENT", "Degaf/1.0")},
                                timeout=timeout)
        return response.json()
    except (requests.RequestException, ValueError):
        logger.warning("Routing server unreachable: %s", host)
        cache.set(down_key, 1, 60)
        return None


# --------------------------------------------------------------------------- OSRM
def _from_osrm(route):
    steps = []
    for leg in route.get("legs", []):
        for step in leg.get("steps", []):
            m = step.get("maneuver", {})
            steps.append({
                "type": m.get("type", ""), "modifier": m.get("modifier", ""), "exit": m.get("exit"),
                "name": step.get("name", ""), "ref": step.get("ref", ""),
                "distance_m": round(step.get("distance", 0)), "duration_s": round(step.get("duration", 0)),
                "location": m.get("location"),
            })
    legs = route.get("legs") or [{}]
    return {"provider": "osrm", "distance_m": float(route.get("distance", 0)),
            "engine_s": float(route.get("duration", 0)), "geometry": route["geometry"]["coordinates"],
            "steps": steps, "summary": legs[0].get("summary", "") or ""}


def _osrm(mode, start, end, heading, timeout, wait, alternatives):
    base = _cfg(mode.upper(), "")
    if not base:
        return []
    url = f"{base.rstrip('/')}/route/v1/driving/{start[1]:.6f},{start[0]:.6f};{end[1]:.6f},{end[0]:.6f}"
    params = {"overview": "full", "geometries": "geojson", "steps": "true",
              "alternatives": "2" if alternatives else "false"}
    if heading is not None:
        params["bearings"] = f"{int(heading) % 360},60;"
    data = _get_json(url, params, timeout, wait)
    if data and data.get("code") != "Ok" and "bearings" in params:
        params.pop("bearings")  # no road in that direction nearby: route without the heading
        data = _get_json(url, params, timeout, wait)
    if not data or data.get("code") != "Ok":
        return []
    out = []
    for route in data.get("routes") or []:
        try:
            out.append(_from_osrm(route))
        except (KeyError, TypeError):
            continue
    return out


# --------------------------------------------------------------------------- Valhalla
def decode_polyline(text, precision=6):
    """Google/Valhalla encoded polyline → [(lat, lng), ...]."""
    coords, index, lat, lng = [], 0, 0, 0
    factor = 10 ** precision
    try:
        while index < len(text):
            for axis in (0, 1):
                shift = result = 0
                while True:
                    b = ord(text[index]) - 63
                    index += 1
                    result |= (b & 0x1F) << shift
                    shift += 5
                    if b < 0x20:
                        break
                delta = ~(result >> 1) if result & 1 else result >> 1
                if axis == 0:
                    lat += delta
                else:
                    lng += delta
            coords.append((lat / factor, lng / factor))
    except IndexError:
        pass
    return coords


def _from_valhalla(trip):
    legs = trip.get("legs") or []
    if not legs:
        return None
    geometry, steps = [], []
    for leg in legs:
        shape = decode_polyline(leg.get("shape", ""))
        for m in leg.get("maneuvers", []):
            index = m.get("begin_shape_index", 0)
            point = shape[min(index, len(shape) - 1)] if shape else None
            kind, modifier = VALHALLA_TYPES.get(m.get("type"), ("continue", "straight"))
            names = m.get("street_names") or m.get("begin_street_names") or []
            steps.append({
                "type": kind, "modifier": modifier, "exit": m.get("roundabout_exit_count"),
                "name": names[0] if names else "", "ref": "",
                "distance_m": round(float(m.get("length", 0)) * 1000), "duration_s": round(float(m.get("time", 0))),
                "location": [point[1], point[0]] if point else None,
            })
        line = [[round(x, 6), round(y, 6)] for y, x in shape]
        if geometry and line and geometry[-1] == line[0]:
            line = line[1:]
        geometry.extend(line)
    summary = trip.get("summary") or {}
    if len(geometry) < 2:
        return None
    roads = []
    for step in steps:
        if step["name"] and step["name"] not in roads and step["distance_m"] > 150:
            roads.append(step["name"])
    return {"provider": "valhalla", "distance_m": float(summary.get("length", 0)) * 1000,
            "engine_s": float(summary.get("time", 0)), "geometry": geometry, "steps": steps,
            "summary": ", ".join(roads[:2])}


def _valhalla(mode, start, end, heading, timeout, wait, alternatives):
    base = _cfg("VALHALLA", "")
    if not base:
        return []
    origin = {"lat": round(start[0], 6), "lon": round(start[1], 6)}
    if heading is not None:
        origin.update(heading=int(heading) % 360, heading_tolerance=60)
    body = {
        "locations": [origin, {"lat": round(end[0], 6), "lon": round(end[1], 6)}],
        "costing": "pedestrian" if mode == "foot" else "auto",
        "directions_options": {"units": "kilometers", "language": "en-US"},
        "shape_format": "polyline6",
    }
    if alternatives:
        body["alternates"] = 2
    if mode == "foot":
        body["costing_options"] = {"pedestrian": {"walking_speed": walk_kmh()}}
    data = _get_json(f"{base.rstrip('/')}/route", {"json": json.dumps(body, separators=(",", ":"))}, timeout, wait)
    if not isinstance(data, dict) or not isinstance(data.get("trip"), dict):
        return []
    trips = [data["trip"]] + [a.get("trip") for a in data.get("alternates") or [] if isinstance(a, dict)]
    out = []
    for trip in trips:
        try:
            route = _from_valhalla(trip) if isinstance(trip, dict) else None
        except (KeyError, TypeError, ValueError):
            route = None
        if route:
            out.append(route)
    return out


# --------------------------------------------------------------------------- choosing
def _rank(candidates, mode):
    """Best route first: walking → shortest; driving → balance of time and distance."""
    for c in candidates:
        c["eta_s"] = realistic_seconds(c["distance_m"], c["engine_s"], mode)
    if mode == "foot":
        return sorted(candidates, key=lambda c: (round(c["distance_m"] / 20), c["eta_s"]))
    shortest = min(c["distance_m"] for c in candidates) or 1
    quickest = min(c["eta_s"] for c in candidates) or 1
    return sorted(candidates, key=lambda c: TIME_WEIGHT * c["eta_s"] / quickest
                  + (1 - TIME_WEIGHT) * c["distance_m"] / shortest)


def _metres(a, b):
    """Metres between [lng, lat] points (equirectangular, fine within a city)."""
    x = math.radians(b[0] - a[0]) * math.cos(math.radians((a[1] + b[1]) / 2))
    y = math.radians(b[1] - a[1])
    return 6371000 * math.hypot(x, y)


def _point_at(line, fraction):
    """The point [lng, lat] at `fraction` of the way along a line."""
    parts = [_metres(line[i], line[i + 1]) for i in range(len(line) - 1)]
    target, run = sum(parts) * fraction, 0.0
    for i, part in enumerate(parts):
        if part and run + part >= target:
            t = (target - run) / part
            return [line[i][0] + (line[i + 1][0] - line[i][0]) * t, line[i][1] + (line[i + 1][1] - line[i][1]) * t]
        run += part
    return line[-1]


def _same(a, b):
    """Two answers that follow the same streets (e.g. both engines found the same way)."""
    if abs(a["distance_m"] - b["distance_m"]) > SAME_ROUTE * max(a["distance_m"], b["distance_m"], 1):
        return False
    return all(_metres(_point_at(a["geometry"], f), _point_at(b["geometry"], f)) < 90 for f in (0.25, 0.5, 0.75))


def _public(route, mode):
    return {"mode": mode, "source": route["provider"], "distance_m": round(route["distance_m"]),
            "duration_s": route["eta_s"], "geometry": route["geometry"], "steps": route["steps"],
            "summary": route.get("summary", "")}


def get_route(start, end, mode="car", wait=True, timeout=None, heading=None, alternatives=True):
    """start/end are (lat, lng). Returns distance (m), a realistic duration (s), the line [[lng, lat], ...],
    turn-by-turn steps and up to two alternative routes.

    heading: direction of travel in degrees (only pass it while moving) so the route starts that way.
    wait=False never blocks for the public servers' rate limit (used by live tracking, which polls often).
    """
    mode = normalise_mode(mode)
    timeout = timeout or _cfg("TIMEOUT", 8)
    bucket = "" if heading is None else str(int(heading) % 360 // 30)
    key = f"route:v2:{mode}:{start[0]:.4f},{start[1]:.4f}:{end[0]:.4f},{end[1]:.4f}:{bucket}:{int(bool(alternatives))}"
    cached = cache.get(key)
    if cached:
        return cached
    if haversine_km(*start, *end) < 0.015:  # already there
        return _straight(start, end, mode)

    jobs = [_pool.submit(engine, mode, start, end, heading, timeout, wait, alternatives) for engine in (_osrm, _valhalla)]
    done, _late = wait_for(jobs, timeout=timeout + (2.5 if wait else 0.5))
    candidates = []
    for job in done:
        try:
            candidates.extend(r for r in job.result() if r["distance_m"] > 0 and len(r["geometry"]) >= 2)
        except Exception:  # noqa: BLE001 - one engine failing must not break directions
            logger.exception("Routing engine failed")
    if not candidates:
        return _straight(start, end, mode)

    ranked = _rank(candidates, mode)
    best = ranked[0]
    others = []
    for route in ranked[1:]:
        if len(others) < 2 and not _same(route, best) and not any(_same(route, o) for o in others) \
                and route["distance_m"] < best["distance_m"] * 1.8:
            others.append(route)
    result = _public(best, mode)
    result["alternatives"] = [_public(r, mode) for r in others] if alternatives else []
    cache.set(key, result, CACHE_SECONDS)
    return result
