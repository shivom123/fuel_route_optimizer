"""Tests for the OpenRouteService client with a mocked session."""

from unittest import mock

import numpy as np
import polyline
import requests
from django.test import SimpleTestCase

from routing.services.ors_client import (
    GeocodeResult,
    ORSClient,
    ORSConfigError,
    ORSNotFound,
    ORSQuotaExceeded,
    ORSRouteError,
    ORSUnavailable,
    RouteResult,
)

KEY = "eyJSECRETKEYVALUE123"


def fake_response(status=200, body=None, text=None, bad_json=False):
    response = mock.Mock()
    response.status_code = status
    response.text = text if text is not None else str(body)
    if bad_json:
        response.json.side_effect = ValueError("no json")
    else:
        response.json.return_value = body
    return response


class ORSClientTests(SimpleTestCase):
    def make(self, response=None, side_effect=None):
        session = mock.MagicMock()
        session.headers = {}
        session.request.return_value = response
        session.request.side_effect = side_effect
        return ORSClient(KEY, "https://api.heigit.org/", 5, session=session), session

    def test_empty_or_placeholder_key_rejected(self):
        for key in ("", "   ", "your-openrouteservice-key"):
            with self.assertRaises(ORSConfigError):
                ORSClient(key, "https://x", 5)

    def test_key_only_in_header(self):
        client, session = self.make(fake_response(body={"features": []}))
        with self.assertRaises(ORSNotFound):
            client.geocode("Nowhere")
        self.assertEqual(session.headers["Authorization"], KEY)
        args, kwargs = session.request.call_args
        self.assertNotIn(KEY, repr(args) + repr(kwargs))

    def test_geocode_success_flips_lon_lat(self):
        body = {
            "features": [
                {
                    "geometry": {"coordinates": [-87.66, 41.88]},
                    "properties": {"label": "Chicago, IL, USA"},
                }
            ]
        }
        client, session = self.make(fake_response(body=body))
        result = client.geocode("Chicago, IL")
        self.assertEqual(result, GeocodeResult("Chicago, IL, USA", 41.88, -87.66))
        method, url = session.request.call_args.args
        self.assertEqual((method, url), ("GET", "https://api.heigit.org/pelias/v1/search"))
        self.assertEqual(session.request.call_args.kwargs["params"]["boundary.country"], "US")

    def test_geocode_no_features(self):
        client, _ = self.make(fake_response(body={"features": []}))
        with self.assertRaises(ORSNotFound):
            client.geocode("zzzz")

    def test_directions_success(self):
        pts = [(41.8781, -87.6298), (40.0, -90.0), (32.7767, -96.797)]
        body = {
            "routes": [
                {
                    "summary": {"distance": 968.2, "duration": 54720},
                    "geometry": polyline.encode(pts),
                }
            ]
        }
        client, session = self.make(fake_response(body=body))
        route = client.directions((41.8781, -87.6298), (32.7767, -96.797))
        self.assertIsInstance(route, RouteResult)
        self.assertEqual(route.distance_miles, 968.2)
        self.assertAlmostEqual(route.duration_hours, 15.2)
        self.assertEqual(route.points.shape, (3, 2))
        np.testing.assert_allclose(route.points[0], (41.8781, -87.6298), atol=1e-4)  # (lat, lng)
        sent = session.request.call_args.kwargs["json"]
        self.assertEqual(sent["coordinates"][0], [-87.6298, 41.8781])  # [lng, lat]
        self.assertEqual(sent["units"], "mi")
        self.assertEqual(sent["radiuses"], [5000, 5000])  # snap off-road city centroids to a road

    def test_status_mapping(self):
        cases = [
            (401, {}, ORSConfigError),
            (429, {}, ORSQuotaExceeded),
            (403, {"error": "Quota exceeded"}, ORSQuotaExceeded),
            (403, {"error": "Access denied"}, ORSConfigError),
            (502, {}, ORSUnavailable),
            (500, {}, ORSUnavailable),
        ]
        for status, body, expected in cases:
            client, _ = self.make(fake_response(status, body))
            with self.assertRaises(expected, msg=f"HTTP {status}"):
                client.directions((1, 1), (2, 2))

    def test_route_error_keeps_ors_message(self):
        body = {
            "error": {"code": 2010, "message": "Could not find routable point within 350.0 meters"}
        }
        client, _ = self.make(fake_response(404, body))
        with self.assertRaises(ORSRouteError) as ctx:
            client.directions((1, 1), (2, 2))
        self.assertIn("Could not find routable point", str(ctx.exception))
        self.assertIn("2010", str(ctx.exception))

    def test_timeout_and_connection_errors(self):
        for exc in (requests.Timeout("slow"), requests.ConnectionError("down")):
            client, _ = self.make(side_effect=exc)
            with self.assertRaises(ORSUnavailable):
                client.geocode("x")

    def test_invalid_json_is_unavailable(self):
        client, _ = self.make(fake_response(200, bad_json=True))
        with self.assertRaises(ORSUnavailable):
            client.geocode("x")

    def test_key_never_logged(self):
        client, _ = self.make(fake_response(401, {"error": f"bad key {KEY}"}))
        with (
            self.assertLogs("routing.services.ors_client", level="INFO") as logs,
            self.assertRaises(ORSConfigError),
        ):
            client.geocode("x")
        joined = "\n".join(logs.output)
        self.assertNotIn(KEY, joined)
        self.assertIn("401", joined)
