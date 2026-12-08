"""Place search for the app's map picker ("Arat Kilo", "Bole Medhanialem", a street or a building).

The phone asks the server rather than a map service directly, so the search keeps working when one service
is slow, blocked or rate-limited:

  1. Photon (komoot)  – fast as-you-type search over OpenStreetMap, biased to where the user is looking.
  2. Nominatim (OSM)  – slower but knows more streets and buildings; asked when Photon finds nothing.
  3. Local gazetteer  – well-known Addis Ababa places and every sub-city / main city, so common names
                         always work, even offline.

Results are cached for a day. Each result: {name, detail, latitude, longitude, kind}.
"""
import hashlib
import logging
import math
import re
import time

import requests
from django.conf import settings
from django.core.cache import cache

from .geo import CITY_CENTRES, SUB_CITY_CENTRES, nearest_area, valid_point

log = logging.getLogger(__name__)

# Ethiopia: lon_min, lat_min, lon_max, lat_max
ETHIOPIA_BBOX = (32.9, 3.3, 48.1, 15.0)

# Well-known places in Addis Ababa (name, latitude, longitude, kind, aliases).
LANDMARKS = [
    ("Arat Kilo", 9.0336, 38.7633, "square", ("4 kilo", "arat kilo", "4kilo", "aratkilo", "አራት ኪሎ")),
    ("Sidist Kilo", 9.0440, 38.7610, "square", ("6 kilo", "sidist kilo", "6kilo", "ስድስት ኪሎ")),
    ("Amist Kilo", 9.0420, 38.7560, "square", ("5 kilo", "amist kilo", "አምስት ኪሎ")),
    ("Meskel Square", 9.0108, 38.7613, "square", ("meskel", "meskel square", "መስቀል አደባባይ")),
    ("Piassa", 9.0350, 38.7510, "neighbourhood", ("piazza", "piassa", "ፒያሳ")),
    ("Merkato", 9.0300, 38.7400, "market", ("mercato", "merkato", "addis mercato", "መርካቶ")),
    ("Mexico Square", 9.0105, 38.7450, "square", ("mexico", "ሜክሲኮ")),
    ("Megenagna", 9.0200, 38.8020, "square", ("megenagna", "መገናኛ")),
    ("Bole International Airport", 8.9779, 38.7993, "airport", ("airport", "bole airport", "ቦሌ አየር ማረፊያ")),
    ("Kazanchis", 9.0180, 38.7700, "neighbourhood", ("kazanchis", "ካዛንቺስ")),
    ("Addis Ababa Stadium", 9.0128, 38.7560, "stadium", ("stadium", "stadiam", "ስታዲየም")),
    ("Bole Medhanialem", 8.9960, 38.7870, "church", ("medhanialem", "bole medhanealem", "መድኃኔዓለም")),
    ("Bole Rwanda", 8.9890, 38.7990, "neighbourhood", ("rwanda", "bole rwanda")),
    ("Edna Mall", 8.9965, 38.7895, "mall", ("edna", "edna mall")),
    ("Bole Atlas", 8.9985, 38.7810, "neighbourhood", ("atlas",)),
    ("Haya Hulet", 9.0130, 38.7830, "neighbourhood", ("22", "haya hulet", "hayahulet", "ሃያ ሁለት")),
    ("Gerji", 8.9980, 38.8140, "neighbourhood", ("gerji", "ገርጂ")),
    ("CMC", 9.0230, 38.8420, "neighbourhood", ("cmc", "ሲኤምሲ")),
    ("Ayat", 9.0290, 38.8780, "neighbourhood", ("ayat", "አያት")),
    ("Summit", 9.0040, 38.8480, "neighbourhood", ("summit", "ሰሚት")),
    ("Gotera", 8.9920, 38.7550, "square", ("gotera", "ጎተራ")),
    ("Saris", 8.9610, 38.7570, "neighbourhood", ("saris", "ሳሪስ")),
    ("Kality", 8.9040, 38.7700, "neighbourhood", ("kaliti", "kality", "ቃሊቲ")),
    ("Jemo", 8.9710, 38.7040, "neighbourhood", ("jemo", "ጀሞ")),
    ("Lebu", 8.9600, 38.7150, "neighbourhood", ("lebu", "ለቡ")),
    ("Torhailoch", 9.0110, 38.7180, "neighbourhood", ("tor hailoch", "torhailoch", "ጦር ኃይሎች")),
    ("Ayer Tena", 8.9930, 38.6950, "neighbourhood", ("ayertena", "ayer tena", "አየር ጤና")),
    ("Shiro Meda", 9.0640, 38.7650, "market", ("shiromeda", "shiro meda", "ሽሮ ሜዳ")),
    ("Kotebe", 9.0300, 38.8420, "neighbourhood", ("kotebe", "ኮተቤ")),
    ("Bisrate Gabriel", 8.9940, 38.7380, "neighbourhood", ("bisrate", "bisrate gabriel")),
    ("Old Airport", 8.9950, 38.7350, "neighbourhood", ("old airport", "ኦልድ ኤርፖርት")),
    ("Sar Bet", 8.9970, 38.7480, "neighbourhood", ("sarbet", "sar bet", "ሳር ቤት")),
    ("Lideta", 9.0120, 38.7350, "neighbourhood", ("lideta",)),
    ("Bambis", 9.0170, 38.7620, "neighbourhood", ("bambis",)),
    ("Legehar", 9.0090, 38.7510, "neighbourhood", ("legehar", "lagare", "ለገሃር")),
    ("Kebena", 9.0400, 38.7790, "neighbourhood", ("kebena", "ቀበና")),
    ("Addis Ababa University (Main Campus)", 9.0430, 38.7620, "university", ("aau", "addis ababa university")),
    ("Black Lion Hospital", 9.0215, 38.7500, "hospital", ("black lion", "tikur anbessa", "ጥቁር አንበሳ")),
    ("St. George's Cathedral", 9.0380, 38.7510, "church", ("st george", "giorgis", "ጊዮርጊስ")),
    ("Holy Trinity Cathedral", 9.0300, 38.7660, "church", ("trinity", "kidist selassie", "ቅድስት ሥላሴ")),
    ("Unity Park", 9.0170, 38.7630, "park", ("unity park", "palace")),
    ("Friendship Park", 9.0180, 38.7700, "park", ("friendship park", "wodaj")),
    ("Entoto", 9.0890, 38.7620, "park", ("entoto", "እንጦጦ")),
    ("Bole Bulbula", 8.9600, 38.7900, "neighbourhood", ("bulbula",)),
    ("Ferensay Legasion", 9.0520, 38.7780, "neighbourhood", ("french legation", "ferensay", "ፈረንሳይ")),
]


def _norm(text):
    return re.sub(r"[\s\-_.'’]+", " ", (text or "").lower()).strip()


def _compact(text):
    return _norm(text).replace(" ", "")


def _km(lat1, lng1, lat2, lng2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    return 12742 * math.asin(min(1.0, math.sqrt(a)))


def _gazetteer():
    for name, lat, lng, kind, aliases in LANDMARKS:
        yield name, lat, lng, kind, aliases, "Addis Ababa"
    for name, (lat, lng) in SUB_CITY_CENTRES.items():
        yield name, lat, lng, "sub_city", (), "Sub-city, Addis Ababa"
    for name, (lat, lng) in CITY_CENTRES.items():
        yield name, lat, lng, "city", (), "Ethiopia"


def local_search(query, limit=8):
    q, qc = _norm(query), _compact(query)
    if len(qc) < 2:
        return []
    scored = []
    for name, lat, lng, kind, aliases, detail in _gazetteer():
        best = 0
        for label in (name, *aliases):
            n, c = _norm(label), _compact(label)
            if c == qc:
                best = max(best, 100)
            elif c.startswith(qc):
                best = max(best, 80)
            elif any(word.startswith(q) for word in n.split()) or qc in c:
                best = max(best, 60)
            elif len(qc) >= 4 and _close(qc, c):
                best = max(best, 40)  # small typos: "arat kil", "megenanga"
        if best:
            scored.append((best, {"name": name, "detail": detail, "latitude": lat, "longitude": lng,
                                  "kind": kind, "source": "local"}))
    scored.sort(key=lambda s: -s[0])
    return [r for _, r in scored[:limit]]


def _close(a, b):
    """True when a is one edit (two for longer words) from b's prefix of the same length: cheap typo tolerance."""
    b = b[: len(a) + 1]
    if abs(len(a) - len(b)) > 1:
        b = b[: len(a)]
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1] <= (2 if len(a) >= 7 else 1)


def _cfg(key, default=None):
    return getattr(settings, "PLACES", {}).get(key, default)


def _http(url, params):
    host = url.split("/")[2]
    if cache.get(f"places:down:{host}"):
        return None
    try:
        res = requests.get(url, params=params, timeout=_cfg("TIMEOUT", 6),
                           headers={"User-Agent": _cfg("USER_AGENT", "Degaf/1.0"), "Accept-Language": params.get("lang", "en")})
        res.raise_for_status()
        return res.json()
    except (requests.RequestException, ValueError) as exc:
        log.warning("Place search via %s failed: %s", host, exc)
        cache.set(f"places:down:{host}", 1, 45)  # don't make every keystroke wait on a broken service
        return None


def _join(*parts):
    seen, out = set(), []
    for part in parts:
        part = (part or "").strip()
        if part and part.lower() not in seen:
            seen.add(part.lower())
            out.append(part)
    return ", ".join(out)


def _photon(query, near, lang, limit):
    url = _cfg("PHOTON", "")
    if not url:
        return None
    params = {"q": query, "limit": limit, "bbox": ",".join(str(v) for v in ETHIOPIA_BBOX)}
    if lang in ("en", "de", "fr"):
        params["lang"] = lang
    if near:
        params.update(lat=near[0], lon=near[1], location_bias_scale=0.4)
    data = _http(f"{url.rstrip('/')}/api/", params)
    if data is None:
        return None
    out = []
    for feature in data.get("features", []):
        p, coords = feature.get("properties", {}), (feature.get("geometry") or {}).get("coordinates") or []
        if len(coords) != 2 or p.get("countrycode", "ET").upper() != "ET":
            continue
        street = _join(p.get("street"), p.get("housenumber")) if p.get("street") else ""
        name = p.get("name") or street or p.get("district") or p.get("city")
        if not name:
            continue
        out.append({"name": name,
                    "detail": _join(street if street != name else "", p.get("district") or p.get("locality"),
                                    p.get("city") or p.get("county"), p.get("state")),
                    "latitude": coords[1], "longitude": coords[0],
                    "kind": p.get("osm_value") or p.get("type") or "place", "source": "photon"})
    return out


def _nominatim_slot():
    # Nominatim's policy: at most one request a second from us.
    for _ in range(10):
        if cache.add("places:nominatim:slot", 1, 1):
            return True
        time.sleep(0.15)
    return False


def _nominatim(query, near, lang, limit):
    url = _cfg("NOMINATIM", "")
    if not url or not _nominatim_slot():
        return None
    params = {"q": query, "format": "jsonv2", "limit": limit, "countrycodes": "et", "addressdetails": 1,
              "accept-language": lang or "en"}
    if near:
        d = 0.25
        params.update(viewbox=f"{near[1] - d},{near[0] + d},{near[1] + d},{near[0] - d}")
    data = _http(f"{url.rstrip('/')}/search", params)
    if data is None:
        return None
    out = []
    for item in data if isinstance(data, list) else []:
        a = item.get("address") or {}
        name = item.get("name") or a.get("road") or (item.get("display_name") or "").split(",")[0]
        try:
            lat, lng = float(item["lat"]), float(item["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"name": name,
                    "detail": _join(a.get("road") if a.get("road") != name else "", a.get("suburb") or a.get("neighbourhood"),
                                    a.get("city") or a.get("town") or a.get("county"), a.get("state")),
                    "latitude": lat, "longitude": lng, "kind": item.get("type") or "place", "source": "nominatim"})
    return out


def _dedupe(results, limit):
    out = []
    for r in results:
        if any(_norm(r["name"]) == _norm(o["name"]) and _km(r["latitude"], r["longitude"], o["latitude"], o["longitude"]) < 0.4
               for o in out):
            continue
        out.append(r)
    return out[:limit]


def search(query, near=None, lang="en", limit=8):
    query = re.sub(r"\s+", " ", (query or "")).strip()[:120]
    if len(query) < 2:
        return []
    near = valid_point(*near) if near else None
    key = "places:q:" + hashlib.sha1(
        f"{_norm(query)}|{lang}|{round(near[0], 1) if near else ''},{round(near[1], 1) if near else ''}".encode()
    ).hexdigest()
    cached = cache.get(key)
    if cached is not None:
        return cached

    local = local_search(query, limit)
    online = _photon(query, near, lang, limit)
    if not online and len(query) >= 3:
        online = _nominatim(query, near, lang, limit) or online
    # An exact well-known name comes first ("arat kilo" → the square, not a shop called Arat Kilo Cafe).
    exact = [r for r in local if _compact(query) in (_compact(r["name"]),)]
    rest = [r for r in local if r not in exact]
    results = _dedupe(exact + (online or []) + rest, limit)
    if near:
        # Within the same quality group keep online order; push far-away online hits after nearby ones.
        results = exact + sorted([r for r in results if r not in exact],
                                 key=lambda r: _km(near[0], near[1], r["latitude"], r["longitude"]) > 60)
    cache.set(key, results, 60 * 60 * 24 if online is not None else 60 * 5)
    return results


def reverse(lat, lng, lang="en"):
    """A readable name for a point: nearest street / place, else the sub-city."""
    point = valid_point(lat, lng)
    if not point:
        return {"name": "", "detail": ""}
    key = f"places:r:{round(point[0], 4)},{round(point[1], 4)}:{lang}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    result = None
    url = _cfg("PHOTON", "")
    if url:
        data = _http(f"{url.rstrip('/')}/reverse", {"lat": point[0], "lon": point[1], "limit": 1})
        for feature in (data or {}).get("features", [])[:1]:
            p = feature.get("properties", {})
            street = _join(p.get("street"), p.get("housenumber")) if p.get("street") else ""
            name = p.get("name") or street
            if name:
                result = {"name": name, "detail": _join(street if street != name else "", p.get("district") or p.get("locality"),
                                                         p.get("city") or p.get("county"))}
    if not result:
        # The closest well-known place within ~600 m, else the area name.
        best = min(LANDMARKS, key=lambda lm: _km(point[0], point[1], lm[1], lm[2]))
        area = nearest_area(*point)
        if _km(point[0], point[1], best[1], best[2]) <= 0.6:
            result = {"name": f"Near {best[0]}", "detail": area}
        else:
            result = {"name": area or "Pinned place", "detail": ""}
    cache.set(key, result, 60 * 60 * 24)
    return result
