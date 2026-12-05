"""Tests for the in-memory station corridor index."""

import numpy as np
from django.test import SimpleTestCase

from routing.services import geo
from routing.services.station_index import StationIndex

MILES_PER_DEG_LAT = 69.05


def make_route():
    lngs = np.arange(-100.0, -90.0 + 1e-9, 0.01)
    points = np.column_stack((np.full_like(lngs, 40.0), lngs))
    return points, geo.cumulative_miles(points)


def record(opis_id, lat, lng, price=3.0):
    return (opis_id, f"S{opis_id}", "addr", "Town", "NE", lat, lng, price)


class StationIndexTests(SimpleTestCase):
    def test_station_near_route_gets_mile_marker_and_offset(self):
        points, cum = make_route()
        index = StationIndex([record(1, 40 + 5 / MILES_PER_DEG_LAT, -95.0)])
        [hit] = index.stations_near_route(points, cum, corridor_miles=10)
        self.assertAlmostEqual(hit.off_route_miles, 5, delta=0.3)
        self.assertAlmostEqual(hit.mile_marker, cum[500], delta=1.5)
        self.assertEqual((hit.opis_id, hit.name, hit.state), (1, "S1", "NE"))

    def test_corridor_width_controls_inclusion(self):
        points, cum = make_route()
        index = StationIndex([record(1, 40 + 30 / MILES_PER_DEG_LAT, -95.0)])
        self.assertEqual(index.stations_near_route(points, cum, corridor_miles=10), [])
        self.assertEqual(len(index.stations_near_route(points, cum, corridor_miles=35)), 1)

    def test_sorted_by_mile_marker_then_price(self):
        points, cum = make_route()
        index = StationIndex(
            [
                record(1, 40.02, -92.0),
                record(2, 40.02, -98.0),
                record(3, 40.02, -95.0, price=3.5),
                record(4, 40.02, -95.0, price=2.5),
            ]
        )
        hits = index.stations_near_route(points, cum, corridor_miles=10)
        self.assertEqual([h.opis_id for h in hits], [2, 4, 3, 1])
        miles = [h.mile_marker for h in hits]
        self.assertEqual(miles, sorted(miles))

    def test_empty_index_and_no_hits(self):
        points, cum = make_route()
        self.assertEqual(StationIndex([]).stations_near_route(points, cum, 10), [])
        far = StationIndex([record(1, 30.0, -95.0)])
        self.assertEqual(far.stations_near_route(points, cum, 10), [])
        self.assertEqual(len(far), 1)
