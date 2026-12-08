"""Directions: two routing engines, the right route for walking vs driving, and realistic arrival times."""
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from apps.core import routing
from apps.core.tests_utils import PlatformTestCase

ROUTING = {
    "CAR": "https://routing.openstreetmap.de/routed-car", "FOOT": "https://routing.openstreetmap.de/routed-foot",
    "VALHALLA": "https://valhalla1.openstreetmap.de", "TIMEOUT": 3, "USER_AGENT": "test",
    "CAR_TRAFFIC_FACTOR": 1.3, "WALK_SPEED_KMH": 4.8,
}
START, END = (9.0300, 38.7620), (9.0330, 38.7480)  # Arat Kilo area → Piassa area


def encode(points, precision=6):
    """Polyline encoder (for building Valhalla answers in tests)."""
    out, last = [], (0, 0)
    for lat, lng in points:
        for value, prev in ((round(lat * 10 ** precision), last[0]), (round(lng * 10 ** precision), last[1])):
            delta = value - prev
            delta = ~(delta << 1) if delta < 0 else delta << 1
            while delta >= 0x20:
                out.append(chr((0x20 | (delta & 0x1F)) + 63))
                delta >>= 5
            out.append(chr(delta + 63))
        last = (round(lat * 10 ** precision), round(lng * 10 ** precision))
    return "".join(out)


def osrm_route(distance, duration, coords, summary="Long Road"):
    return {"distance": distance, "duration": duration, "geometry": {"coordinates": coords},
            "legs": [{"summary": summary, "steps": [
                {"maneuver": {"type": "depart", "location": coords[0]}, "name": "Start Rd", "distance": distance,
                 "duration": duration},
                {"maneuver": {"type": "turn", "modifier": "left", "location": coords[1]}, "name": "Long Road",
                 "distance": 10, "duration": 3},
                {"maneuver": {"type": "arrive", "location": coords[-1]}, "name": "", "distance": 0, "duration": 0},
            ]}]}


LONG_WAY = [[38.7620, 9.0300], [38.7600, 9.0420], [38.7520, 9.0440], [38.7480, 9.0330]]  # around the north
DIRECT = [[38.7620, 9.0300], [38.7550, 9.0310], [38.7480, 9.0330]]  # straight across


def valhalla_trip(points_lnglat, km, seconds, street="Direct Street"):
    shape = encode([(lat, lng) for lng, lat in points_lnglat])
    return {"trip": {"status": 0, "summary": {"length": km, "time": seconds}, "legs": [{
        "shape": shape, "summary": {"length": km, "time": seconds},
        "maneuvers": [
            {"type": 1, "street_names": [street], "length": km - 0.2, "time": seconds - 60, "begin_shape_index": 0},
            {"type": 15, "street_names": ["Piassa Road"], "length": 0.2, "time": 60, "begin_shape_index": 1},
            {"type": 4, "length": 0, "time": 0, "begin_shape_index": len(points_lnglat) - 1},
        ]}]}}


def answer(osrm=None, valhalla=None, calls=None):
    """Fake routing servers: OSRM for car/foot URLs, Valhalla for its URL (None = server down)."""
    def get(url, params=None, **kwargs):
        if calls is not None:
            calls.append((url, dict(params or {})))
        data = valhalla if "valhalla" in url else osrm
        if data is None:
            raise routing.requests.ConnectionError("down")
        return mock.Mock(json=mock.Mock(return_value=data))
    return get


@override_settings(ROUTING=ROUTING)
class RouteChoiceTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_walking_takes_the_shortest_way_from_either_engine(self):
        osrm = {"code": "Ok", "routes": [osrm_route(2400, 1850, LONG_WAY)]}
        valhalla = valhalla_trip(DIRECT, 1.6, 1260)
        with mock.patch("apps.core.routing.requests.get", side_effect=answer(osrm, valhalla)):
            route = routing.get_route(START, END, "foot")
        self.assertEqual(route["source"], "valhalla")
        self.assertEqual(route["distance_m"], 1600)
        self.assertEqual(route["geometry"][0], [38.762, 9.03])
        # walking pace: 1.6 km at 4.8 km/h = 20 min
        self.assertEqual(round(route["duration_s"] / 60), 21)
        self.assertEqual([s["type"] for s in route["steps"]], ["depart", "turn", "arrive"])
        self.assertEqual(route["steps"][1]["modifier"], "left")
        self.assertEqual(route["steps"][1]["name"], "Piassa Road")
        self.assertEqual(route["steps"][1]["location"], [38.755, 9.031])
        self.assertEqual(route["alternatives"][0]["distance_m"], 2400)  # the long way is offered, not chosen

    def test_driving_prefers_a_much_shorter_road_that_is_only_a_little_slower(self):
        osrm = {"code": "Ok", "routes": [osrm_route(2400, 240, LONG_WAY), osrm_route(1500, 290, DIRECT, "Short")]}
        with mock.patch("apps.core.routing.requests.get", side_effect=answer(osrm, None)):
            route = routing.get_route(START, END, "car")
        self.assertEqual(route["distance_m"], 1500)
        self.assertEqual(route["duration_s"], round(290 * 1.3))  # traffic factor

    def test_driving_keeps_the_fast_road_when_it_saves_real_time(self):
        osrm = {"code": "Ok", "routes": [osrm_route(2000, 200, LONG_WAY), osrm_route(1600, 420, DIRECT)]}
        with mock.patch("apps.core.routing.requests.get", side_effect=answer(osrm, None)):
            route = routing.get_route(START, END, "car")
        self.assertEqual(route["distance_m"], 2000)

    def test_walk_and_drive_times_differ_even_without_a_server(self):
        with mock.patch("apps.core.routing.requests.get", side_effect=answer(None, None)):
            car = routing.get_route(START, END, "car")
            foot = routing.get_route(START, END, "walk")
        self.assertEqual((car["source"], foot["source"]), ("estimate", "estimate"))
        self.assertGreater(foot["duration_s"], car["duration_s"] * 3)

    def test_same_route_from_both_engines_is_not_an_alternative(self):
        osrm = {"code": "Ok", "routes": [osrm_route(1600, 300, DIRECT)]}
        valhalla = valhalla_trip(DIRECT, 1.61, 330)
        with mock.patch("apps.core.routing.requests.get", side_effect=answer(osrm, valhalla)):
            route = routing.get_route(START, END, "car")
        self.assertEqual(route["alternatives"], [])

    def test_heading_sent_while_driving(self):
        calls = []
        osrm = {"code": "Ok", "routes": [osrm_route(1600, 300, DIRECT)]}
        with mock.patch("apps.core.routing.requests.get", side_effect=answer(osrm, None, calls)):
            routing.get_route(START, END, "car", heading=275)
        sent = {url: params for url, params in calls}
        car = next(p for u, p in sent.items() if "routed-car" in u)
        self.assertEqual(car["bearings"], "275,60;")
        valhalla = next(p for u, p in sent.items() if "valhalla" in u)
        self.assertIn('"heading":275', valhalla["json"])
        self.assertIn('"costing":"auto"', valhalla["json"])

    def test_realistic_times_stay_believable(self):
        self.assertEqual(routing.realistic_seconds(1000, 10, "car"), 60)  # never faster than 60 km/h
        self.assertEqual(routing.realistic_seconds(1000, 10, "foot"), 750)  # 4.8 km/h walking
        self.assertEqual(routing.realistic_seconds(1000, 5000, "foot"), 1200)  # never slower than 3 km/h

    def test_polyline_decoding(self):
        points = [(9.03, 38.762), (9.031, 38.755), (9.033, 38.748)]
        self.assertEqual([tuple(round(v, 6) for v in p) for p in routing.decode_polyline(encode(points))], points)
        self.assertEqual(routing.decode_polyline("??_"), [(0.0, 0.0)])  # broken text: what could be read


@override_settings(ROUTING=ROUTING)
class RouteApiModeTests(PlatformTestCase):
    def test_route_api_passes_heading_only_when_moving(self):
        calls = []
        osrm = {"code": "Ok", "routes": [osrm_route(1600, 300, DIRECT)]}
        with mock.patch("apps.core.routing.requests.get", side_effect=answer(osrm, None, calls)):
            self.client.get("/api/v1/route/", {"from": "9.03,38.762", "to": "9.033,38.748", "mode": "car",
                                               "heading": "90", "speed": "0.5"})
            standing = [p for u, p in calls if "routed-car" in u][0]
            cache.clear()
            calls.clear()
            self.client.get("/api/v1/route/", {"from": "9.03,38.762", "to": "9.033,38.748", "mode": "car",
                                               "heading": "90", "speed": "9"})
            moving = [p for u, p in calls if "routed-car" in u][0]
        self.assertNotIn("bearings", standing)
        self.assertEqual(moving["bearings"], "90,60;")
