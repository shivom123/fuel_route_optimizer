"""API and map page tests with a fake ORS client (no network)."""

import tempfile
from decimal import Decimal
from io import StringIO
from unittest import mock

import numpy as np
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework.throttling import AnonRateThrottle

from routing.services import geo
from routing.services.ors_client import (
    GeocodeResult,
    ORSConfigError,
    ORSNotFound,
    ORSQuotaExceeded,
    ORSRouteError,
    ORSUnavailable,
    RouteResult,
)
from routing.services.route_planner import (
    LocationNotFoundError,
    RouteNotPossibleError,
    RoutePlanner,
    RoutingConfigError,
    RoutingQuotaError,
    RoutingUnavailableError,
    _money,
    _translate_ors_error,
)
from routing.services.station_index import StationIndex

PLACES = {  # all on lat 40 so distances are easy to reason about
    "alpha, xx": (40.0, -100.0),
    "beta, yy": (40.0, -88.0),  # ~636 miles east of alpha
    "gamma, zz": (40.0, -95.0),  # ~265 miles east of alpha
}


class FakeORS:
    """Stands in for ORSClient: counts calls and routes in a straight line."""

    def __init__(self, geocode_error=None, directions_error=None):
        self.geocode_calls = 0
        self.directions_calls = 0
        self.geocode_error = geocode_error
        self.directions_error = directions_error

    def geocode(self, text):
        self.geocode_calls += 1
        if self.geocode_error:
            raise self.geocode_error
        try:
            lat, lng = PLACES[" ".join(text.lower().split())]
        except KeyError:
            raise ORSNotFound(f"No location found for '{text}'.") from None
        return GeocodeResult(text.title(), lat, lng)

    def directions(self, start, end):
        self.directions_calls += 1
        if self.directions_error:
            raise self.directions_error
        lats = np.linspace(start[0], end[0], 400)
        lngs = np.linspace(start[1], end[1], 400)
        points = np.column_stack((lats, lngs))
        miles = float(geo.cumulative_miles(points)[-1])
        return RouteResult(miles, miles / 60, points)

    @property
    def total_calls(self):
        return self.geocode_calls + self.directions_calls


def station(opis_id, lng, lat_offset_miles=2.0, price=3.0):
    return (
        opis_id,
        f"Station {opis_id}",
        "1 Main St",
        "Townsville",
        "NE",
        40.0 + lat_offset_miles / 69.05,
        lng,
        price,
    )


def corridor_stations():
    return StationIndex(
        [station(1, -97.0, price=3.4), station(2, -94.0, price=3.1), station(3, -91.0, price=3.3)]
    )


class ApiTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.client_api = APIClient()
        self.fake = FakeORS()
        self.index = corridor_stations()
        patches = [
            mock.patch(
                "routing.services.route_planner.get_ors_client", side_effect=lambda: self.fake
            ),
            mock.patch(
                "routing.services.route_planner.get_station_index", side_effect=lambda: self.index
            ),
            mock.patch("routing.views.get_station_index", side_effect=lambda: self.index),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def post(self, start="Alpha, XX", finish="Beta, YY", **extra):
        return self.client_api.post(
            "/api/route/", {"start": start, "finish": finish, **extra}, format="json"
        )


class RoutePlanApiTests(ApiTestCase):
    def test_text_inputs_full_response(self):
        response = self.post()
        self.assertEqual(response.status_code, 200)
        body = response.json()
        for key in (
            "start",
            "finish",
            "total_distance_miles",
            "estimated_duration_hours",
            "total_gallons_purchased",
            "total_fuel_cost",
            "currency",
            "vehicle",
            "fuel_stops",
            "note",
            "route",
            "meta",
            "map_url",
        ):
            self.assertIn(key, body)
        self.assertEqual(body["route"]["type"], "FeatureCollection")
        kinds = [f["properties"]["kind"] for f in body["route"]["features"]]
        self.assertEqual(kinds[:3], ["route", "start", "finish"])
        self.assertEqual(kinds.count("fuel_stop"), len(body["fuel_stops"]))
        self.assertGreaterEqual(len(body["fuel_stops"]), 1)
        self.assertEqual(body["meta"]["external_api_calls"], 3)
        self.assertFalse(body["meta"]["cached"])
        self.assertIn("/map/?start=Alpha%2C+XX&finish=Beta%2C+YY", body["map_url"])
        first = body["route"]["features"][0]["geometry"]["coordinates"][0]
        self.assertEqual(first[0], -100.0)  # GeoJSON is [lng, lat]
        self.assertAlmostEqual(first[1], 40.0, places=3)

    def test_repeat_request_is_cached(self):
        first = self.post().json()
        calls = self.fake.total_calls
        second = self.post().json()
        self.assertTrue(second["meta"]["cached"])
        self.assertEqual(second["meta"]["external_api_calls"], 0)
        self.assertEqual(self.fake.total_calls, calls)
        self.assertEqual(first["total_fuel_cost"], second["total_fuel_cost"])

    def test_cache_key_ignores_case_and_spacing(self):
        self.post()
        calls = self.fake.total_calls
        self.assertTrue(self.post(start="  ALPHA,   xx ").json()["meta"]["cached"])
        self.assertEqual(self.fake.total_calls, calls)

    def test_coordinate_inputs_use_one_call(self):
        body = self.post("40.0,-100.0", "40.0, -88.0").json()
        self.assertEqual(body["meta"]["external_api_calls"], 1)
        self.assertEqual(self.fake.geocode_calls, 0)

    def test_geocode_cache_reused_for_new_finish(self):
        self.post()
        before = self.fake.total_calls
        body = self.post(finish="Gamma, ZZ").json()
        self.assertEqual(body["meta"]["external_api_calls"], 2)  # finish geocode + directions
        self.assertEqual(self.fake.total_calls - before, 2)

    def test_validation_errors(self):
        response = self.client_api.post("/api/route/", {"start": "Alpha, XX"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_request")
        self.assertIn("finish", response.json()["detail"])
        self.assertEqual(self.post(corridor_miles=100).status_code, 400)

    def test_other_errors_use_drf_default_handling(self):
        response = self.client_api.get("/api/route/")
        self.assertEqual(response.status_code, 405)
        self.assertIn("not allowed", response.json()["detail"])

    def test_outside_usa(self):
        response = self.post("45.4215,-75.6972", "Beta, YY")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "location_outside_usa")

    def test_canadian_province_text_is_rejected_without_geocoding(self):
        for text in ("Toronto, ON", "Vancouver BC", "Ottawa, Canada"):
            response = self.post(text, "Beta, YY")
            self.assertEqual(
                (response.status_code, response.json()["error"]),
                (400, "location_outside_usa"),
                text,
            )
        self.assertEqual(self.fake.total_calls, 0)

    def test_invalid_coordinates_and_same_place(self):
        self.assertEqual(self.post("95,10", "Beta, YY").json()["error"], "invalid_location")
        same = self.post("40.0,-100.0", "40.0,-100.0")
        self.assertEqual((same.status_code, same.json()["error"]), (400, "invalid_location"))

    def test_location_not_found(self):
        response = self.post("Nowhere, QQ", "Beta, YY")
        self.assertEqual(
            (response.status_code, response.json()["error"]), (400, "location_not_found")
        )

    def test_wider_corridor_used_when_needed(self):
        self.index = StationIndex(
            [station(1, -97.0, 18), station(2, -94.0, 18), station(3, -91.0, 18)]
        )
        response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["meta"]["corridor_miles_used"], 25)

    def test_no_coverage(self):
        self.index = StationIndex([(1, "Far", "x", "Faraway", "TX", 30.0, -95.0, 3.0)])
        response = self.post()
        self.assertEqual(
            (response.status_code, response.json()["error"]), (422, "no_fuel_coverage")
        )

    def test_stations_not_loaded(self):
        self.index = StationIndex([])
        response = self.post()
        self.assertEqual(
            (response.status_code, response.json()["error"]), (503, "stations_not_loaded")
        )

    def test_ors_failures_map_to_statuses(self):
        cases = [
            (ORSUnavailable("down"), 502, "routing_unavailable"),
            (ORSQuotaExceeded("quota"), 429, "routing_quota_exceeded"),
            (ORSConfigError("key abc123 rejected"), 500, "routing_not_configured"),
        ]
        for error, status, code in cases:
            cache.clear()
            self.fake = FakeORS(directions_error=error)
            response = self.post("40.0,-100.0", "40.0,-88.0")
            self.assertEqual((response.status_code, response.json()["error"]), (status, code))
            self.assertNotIn("abc123", response.content.decode())

    def test_short_route_needs_no_stops(self):
        body = self.post(finish="Gamma, ZZ").json()
        self.assertEqual(body["fuel_stops"], [])
        self.assertEqual(body["total_fuel_cost"], 0)
        self.assertIn("within the vehicle range", body["note"])


class PlannerInternalsTests(ApiTestCase):
    def test_money_is_exact_to_the_cent(self):
        self.assertEqual(_money(Decimal("0.125")), Decimal("0.13"))  # halves round up
        self.assertEqual(_money(Decimal("2.675")), Decimal("2.68"))
        self.index = StationIndex(
            [station(i, -100 + i * 0.7, price=2.9 + (i % 7) * 0.037) for i in range(1, 15)]
        )
        for finish in ("Beta, YY", "Gamma, ZZ"):
            body = self.post(finish=finish).json()
            costs = [Decimal(str(s["cost"])) for s in body["fuel_stops"]]
            self.assertEqual(sum(costs, Decimal(0)), Decimal(str(body["total_fuel_cost"])))
            for stop_cost in costs:
                self.assertEqual(stop_cost, stop_cost.quantize(Decimal("0.01")))

    def test_cached_result_is_not_shared_between_callers(self):
        planner = RoutePlanner(client=self.fake, index=self.index)
        first = planner.plan("Alpha, XX", "Beta, YY", 10)
        first["fuel_stops"].clear()
        first["meta"]["tampered"] = True
        second = planner.plan("Alpha, XX", "Beta, YY", 10)
        third = planner.plan("Alpha, XX", "Beta, YY", 10)
        self.assertTrue(second["fuel_stops"])
        self.assertNotIn("tampered", second["meta"])
        self.assertIsNot(second, third)
        self.assertTrue(second["meta"]["cached"])

    def test_external_calls_are_counted_per_request(self):
        planner = RoutePlanner(client=self.fake, index=self.index)
        self.assertEqual(planner.plan("Alpha, XX", "Beta, YY", 10)["meta"]["external_api_calls"], 3)
        self.assertEqual(
            planner.plan("Alpha, XX", "Gamma, ZZ", 10)["meta"]["external_api_calls"], 2
        )

    def test_ors_errors_map_to_planner_errors(self):
        cases = [
            (ORSNotFound("x"), LocationNotFoundError, "Could not find a location for 'Nowhere'."),
            (
                ORSRouteError("point not found (ORS error 2010)"),
                RouteNotPossibleError,
                "point not found",
            ),
            (ORSQuotaExceeded("q"), RoutingQuotaError, "quota"),
            (ORSUnavailable("u"), RoutingUnavailableError, "temporarily unavailable"),
            (ORSConfigError("secret-key-details"), RoutingConfigError, "not configured"),
        ]
        for exc, planner_class, text in cases:
            error = _translate_ors_error(exc, "Nowhere")
            self.assertIsInstance(error, planner_class)
            self.assertIn(text, str(error))
        self.assertNotIn(
            "secret-key-details", str(_translate_ors_error(ORSConfigError("secret-key-details")))
        )


class ThrottleTests(ApiTestCase):
    def test_31st_call_in_a_minute_is_throttled(self):
        # DRF reads rates when the class is defined, so patch the class-level table.
        with mock.patch.dict(AnonRateThrottle.THROTTLE_RATES, {"anon": "30/min"}):
            for _ in range(30):
                self.assertEqual(
                    self.client_api.post("/api/route/", {}, format="json").status_code, 400
                )
            response = self.client_api.post("/api/route/", {}, format="json")
            health = self.client_api.get("/api/health/")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"], "throttled")
        self.assertIn("Retry-After", response.headers)
        self.assertEqual(health.status_code, 200)  # health is never throttled


class PageTests(ApiTestCase):
    def test_map_with_params_renders_route(self):
        response = self.client.get("/map/", {"start": "Alpha, XX", "finish": "Beta, YY"})
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("leaflet", html.lower())
        self.assertIn('id="route-data"', html)
        self.assertIn("Fuel stops", html)

    def test_map_without_params_shows_form(self):
        response = self.client.get("/map/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('name="start"', html)
        self.assertNotIn('id="route-data"', html)

    def test_map_tiles_send_referer_for_osm(self):
        response = self.client.get("/map/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("tile.openstreetmap.org", html)
        self.assertIn('referrerPolicy: "strict-origin-when-cross-origin"', html)

    def test_map_error_keeps_form_and_status(self):
        response = self.client.get("/map/", {"start": "Nowhere, QQ", "finish": "Beta, YY"})
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Could not find a location", status_code=400)
        self.assertContains(response, "Nowhere, QQ", status_code=400)

    def test_openapi_schema_and_docs_are_served(self):
        schema = self.client_api.get("/api/schema/?format=json")
        self.assertEqual(schema.status_code, 200)
        self.assertIn("/api/route/", schema.json()["paths"])
        self.assertEqual(self.client.get("/api/docs/").status_code, 200)

    def test_openapi_schema_validates_without_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            call_command(
                "spectacular",
                validate=True,
                fail_on_warn=True,
                file=f"{tmp}/schema.yml",
                stderr=StringIO(),
            )

    def test_root_redirects_to_map(self):
        self.assertRedirects(self.client.get("/"), "/map/")

    def test_health(self):
        response = self.client_api.get("/api/health/")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual((body["status"], body["stations_loaded"]), ("ok", 3))
        self.assertIsInstance(body["ors_configured"], bool)
        self.assertNotIn("key", " ".join(body))
