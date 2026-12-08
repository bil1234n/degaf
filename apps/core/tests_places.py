from unittest import mock

import requests
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from . import places

PHOTON_OK = {"features": [
    {"geometry": {"coordinates": [38.7631, 9.0338]},
     "properties": {"name": "Arat Kilo Cafe", "street": "Arat Kilo Rd", "city": "Addis Ababa", "countrycode": "ET",
                    "osm_value": "cafe"}},
    {"geometry": {"coordinates": [38.7, 9.0]},
     "properties": {"name": "Somewhere in Kenya", "countrycode": "KE"}},
]}


class _Res:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


@override_settings(PLACES={"PHOTON": "https://photon.test", "NOMINATIM": "https://nominatim.test", "TIMEOUT": 1})
class PlaceSearchTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def test_known_place_works_offline(self):
        with mock.patch("apps.core.places.requests.get", side_effect=requests.ConnectionError("blocked")):
            res = self.client.get("/api/v1/places/", {"q": "Arat kilo", "lat": 9.01, "lng": 38.76})
        self.assertEqual(res.status_code, 200)
        first = res.data["results"][0]
        self.assertEqual(first["name"], "Arat Kilo")
        self.assertAlmostEqual(first["latitude"], 9.0336)

    def test_aliases_and_typos(self):
        with mock.patch("apps.core.places.requests.get", side_effect=requests.ConnectionError("blocked")):
            self.assertEqual(places.search("4 kilo")[0]["name"], "Arat Kilo")
            self.assertEqual(places.search("megenanga")[0]["name"], "Megenagna")
            self.assertEqual(places.search("bole")[0]["name"], "Bole")
            self.assertEqual(places.search("x"), [])

    def test_online_results_merged_and_foreign_dropped(self):
        with mock.patch("apps.core.places.requests.get", return_value=_Res(PHOTON_OK)) as get:
            results = places.search("arat kilo", near=(9.01, 38.76))
        names = [r["name"] for r in results]
        self.assertEqual(names[0], "Arat Kilo")  # exact well-known name first
        self.assertIn("Arat Kilo Cafe", names)
        self.assertNotIn("Somewhere in Kenya", names)
        self.assertIn("photon.test", get.call_args.args[0])

    def test_nominatim_when_photon_finds_nothing(self):
        nominatim = [{"name": "Churchill Avenue", "lat": "9.025", "lon": "38.750", "type": "road",
                      "address": {"city": "Addis Ababa"}}]

        def fake(url, **kw):
            return _Res({"features": []} if "photon" in url else nominatim)

        with mock.patch("apps.core.places.requests.get", side_effect=fake):
            results = places.search("churchill")
        self.assertEqual(results[0]["name"], "Churchill Avenue")
        self.assertEqual(results[0]["source"], "nominatim")

    def test_reverse_falls_back_to_landmark(self):
        with mock.patch("apps.core.places.requests.get", side_effect=requests.ConnectionError("blocked")):
            res = self.client.get("/api/v1/places/reverse/", {"lat": 9.0337, "lng": 38.7634})
        self.assertEqual(res.data["name"], "Near Arat Kilo")
        self.assertIn("Addis Ababa", res.data["detail"])
