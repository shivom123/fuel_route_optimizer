"""Tests for the geometry helpers."""

import math

import numpy as np
from django.test import SimpleTestCase

from routing.services import geo


class GeoTests(SimpleTestCase):
    def test_haversine_nyc_to_la(self):
        miles = geo.haversine_miles(40.7128, -74.0060, 34.0522, -118.2437)
        self.assertAlmostEqual(miles, 2445, delta=10)

    def test_haversine_array_matches_scalar(self):
        arr = geo.haversine_miles_array(
            np.array([40.7128]),
            np.array([-74.0060]),
            np.array([34.0522, 41.8781]),
            np.array([-118.2437, -87.6298]),
        )
        self.assertEqual(arr.shape, (2,))
        self.assertAlmostEqual(arr[0], geo.haversine_miles(40.7128, -74.0060, 34.0522, -118.2437))

    def test_cumulative_miles_monotonic_from_zero(self):
        pts = np.array([[40.0, -90.0], [40.5, -90.0], [41.0, -90.5]])
        cum = geo.cumulative_miles(pts)
        self.assertEqual(cum[0], 0.0)
        self.assertTrue(np.all(np.diff(cum) > 0))
        self.assertEqual(cum.shape, (3,))

    def test_cumulative_miles_single_point(self):
        self.assertEqual(list(geo.cumulative_miles(np.array([[1.0, 2.0]]))), [0.0])

    def test_scale_to_total_hits_total_exactly(self):
        cum = geo.cumulative_miles(np.array([[40.0, -90.0], [40.5, -90.0], [41.0, -90.5]]))
        scaled = geo.scale_to_total(cum, 123.456)
        self.assertEqual(scaled[-1], 123.456)
        self.assertEqual(scaled[0], 0.0)

    def test_scale_to_total_zero_length_is_safe(self):
        scaled = geo.scale_to_total(np.zeros(3), 50.0)
        self.assertEqual(list(scaled), [0.0, 0.0, 0.0])

    def test_sample_indices_keeps_ends_and_spacing(self):
        cum = np.linspace(0, 100, 1001)  # 0.1 mile apart
        idx = geo.sample_indices(cum, 1.0)
        self.assertEqual(idx[0], 0)
        self.assertEqual(idx[-1], 1000)
        gaps = np.diff(cum[idx])
        self.assertTrue(np.all(gaps[:-1] >= 1.0 - 1e-9))
        self.assertLess(len(idx), 150)

    def test_sample_indices_short_path(self):
        self.assertEqual(list(geo.sample_indices(np.array([0.0, 0.2]), 1.0)), [0, 1])
        self.assertEqual(list(geo.sample_indices(np.array([0.0]), 1.0)), [0])

    def test_unit_vectors_are_unit_length(self):
        vecs = geo.to_unit_vectors(np.array([0.0, 41.88, -33.0]), np.array([0.0, -87.63, 151.0]))
        self.assertEqual(vecs.shape, (3, 3))
        np.testing.assert_allclose(np.linalg.norm(vecs, axis=1), 1.0)

    def test_miles_to_chord_small_distance(self):
        self.assertAlmostEqual(geo.miles_to_chord(10), 10 / geo.EARTH_RADIUS_MILES, places=6)
        self.assertAlmostEqual(geo.miles_to_chord(math.pi * geo.EARTH_RADIUS_MILES), 2.0)

    def test_parse_latlng_valid_forms(self):
        self.assertEqual(geo.parse_latlng("41.88,-87.63"), (41.88, -87.63))
        self.assertEqual(geo.parse_latlng("41.88, -87.63"), (41.88, -87.63))
        self.assertEqual(geo.parse_latlng(" 41.88 , -87.63 "), (41.88, -87.63))

    def test_parse_latlng_not_a_pair(self):
        self.assertIsNone(geo.parse_latlng("Chicago, IL"))
        self.assertIsNone(geo.parse_latlng(""))

    def test_parse_latlng_out_of_range(self):
        with self.assertRaises(ValueError):
            geo.parse_latlng("95,10")
        with self.assertRaises(ValueError):
            geo.parse_latlng("10,190")

    def test_is_in_usa(self):
        self.assertTrue(geo.is_in_usa(41.8781, -87.6298))  # Chicago
        self.assertTrue(geo.is_in_usa(21.3069, -157.8583))  # Honolulu
        self.assertTrue(geo.is_in_usa(61.2181, -149.9003))  # Anchorage
        self.assertFalse(geo.is_in_usa(43.6532, -79.3832))  # Toronto
        self.assertFalse(geo.is_in_usa(45.4215, -75.6972))  # Ottawa
        self.assertFalse(geo.is_in_usa(45.5019, -73.5674))  # Montreal
        self.assertTrue(geo.is_in_usa(44.9, -74.9))  # Massena NY
        self.assertFalse(geo.is_in_usa(19.4326, -99.1332))  # Mexico City
        self.assertFalse(geo.is_in_usa(51.5074, -0.1278))  # London
