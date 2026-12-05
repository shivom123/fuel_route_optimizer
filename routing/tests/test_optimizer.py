"""Tests for the fuel optimizer, including a brute-force optimality check."""

import math
import random
import unittest
from collections import namedtuple

from routing.services.optimizer import NoReachableStationError, plan_fuel_stops

Stn = namedtuple("Stn", "mile_marker price")


class OptimizerTests(unittest.TestCase):
    def test_short_route_needs_no_stop(self):
        plan = plan_fuel_stops([Stn(100, 3.0)], 300)
        self.assertEqual(plan.stops, [])
        self.assertEqual(plan.total_cost, 0)
        self.assertEqual(plan.total_gallons, 0)
        self.assertIn("within the vehicle range", plan.note)

    def test_exactly_500_miles_needs_no_stop(self):
        plan = plan_fuel_stops([Stn(250, 3.0)], 500)
        self.assertEqual(plan.stops, [])
        self.assertIsNotNone(plan.note)

    def test_goes_to_cheapest_station_in_range(self):
        # Start -> $3.00 at 450 (cheapest in range); 50 miles left there,
        # buy 400 miles = 40 gal * $3.00 = $120 to finish at 900.
        plan = plan_fuel_stops([Stn(300, 4.00), Stn(450, 3.00)], 900)
        self.assertEqual(len(plan.stops), 1)
        stop = plan.stops[0]
        self.assertEqual(stop.mile_marker, 450)
        self.assertAlmostEqual(stop.fuel_on_arrival_miles, 50)
        self.assertAlmostEqual(stop.gallons, 40)
        self.assertAlmostEqual(stop.cost, 120)
        self.assertAlmostEqual(plan.total_cost, 120)
        self.assertIsNone(plan.note)

    def test_buys_only_enough_to_reach_cheaper_station(self):
        plan = plan_fuel_stops([Stn(400, 4.00), Stn(600, 3.00), Stn(900, 5.00)], 1000)
        first, second = plan.stops
        self.assertEqual(first.mile_marker, 400)
        self.assertAlmostEqual(first.gallons, 10)  # 100 miles to reach mile 600 on empty
        self.assertAlmostEqual(first.cost, 40)
        self.assertEqual(second.mile_marker, 600)
        self.assertAlmostEqual(second.gallons, 40)  # 400 miles to the finish
        self.assertAlmostEqual(plan.total_cost, 160)

    def test_fills_tank_when_everything_ahead_is_pricier(self):
        plan = plan_fuel_stops([Stn(300, 3.00), Stn(600, 4.00)], 1000)
        first, second = plan.stops
        self.assertAlmostEqual(first.gallons, 30)  # 200 left + 300 = full 500
        self.assertAlmostEqual(first.cost, 90)
        self.assertAlmostEqual(second.fuel_on_arrival_miles, 200)
        self.assertAlmostEqual(second.gallons, 20)
        self.assertAlmostEqual(plan.total_cost, 170)

    def test_gap_over_range_raises_with_position(self):
        with self.assertRaises(NoReachableStationError) as ctx:
            plan_fuel_stops([Stn(100, 3.0), Stn(700, 3.0)], 1200)
        self.assertEqual(ctx.exception.at_mile, 100)
        self.assertEqual(ctx.exception.gap_miles, 600)
        self.assertIn("after mile 100.0", str(ctx.exception))

    def test_no_stations_on_long_route_raises(self):
        with self.assertRaises(NoReachableStationError) as ctx:
            plan_fuel_stops([], 800)
        self.assertEqual(ctx.exception.at_mile, 0)

    def test_arrives_empty_with_no_wasted_fuel(self):
        plan = plan_fuel_stops([Stn(300, 3.00)], 700)
        self.assertAlmostEqual(plan.total_gallons * 10, 700 - 500)

    def test_duplicate_mile_marker_uses_cheaper(self):
        plan = plan_fuel_stops([Stn(300, 4.00), Stn(300, 3.50)], 700)
        self.assertEqual(plan.stops[0].price, 3.50)

    def test_stations_at_or_beyond_the_endpoints_are_ignored(self):
        with self.assertRaises(NoReachableStationError):
            plan_fuel_stops([Stn(0, 1.0), Stn(900, 1.0), Stn(950, 1.0)], 900)

    def test_invalid_inputs(self):
        for kwargs in (
            {"total_miles": -1},
            {"total_miles": 10, "range_miles": 0},
            {"total_miles": 10, "mpg": 0},
        ):
            with self.assertRaises(ValueError):
                plan_fuel_stops([], **kwargs)


def dp_min_cost(positions, prices, total, tank):
    """Brute force: integer miles/fuel; min cost with a free full starting tank."""
    nodes = sorted(zip(positions, prices, strict=True))
    pos = [0] + [p for p, _ in nodes] + [total]
    price = [0] + [c for _, c in nodes] + [0]
    inf = math.inf
    dp = [inf] * (tank + 1)
    dp[tank] = 0
    for i in range(len(pos) - 1):
        d = pos[i + 1] - pos[i]
        nd = [inf] * (tank + 1)
        for f, base in enumerate(dp):
            if base == inf:
                continue
            for f2 in range(f, tank + 1):
                if d <= f2:
                    nd[f2 - d] = min(nd[f2 - d], base + (f2 - f) * price[i])
        dp = nd
    return min(dp)


class OptimalityTests(unittest.TestCase):
    def test_greedy_matches_dynamic_programming(self):
        feasible = infeasible = 0
        for seed in range(300):
            rng = random.Random(seed)
            tank = 10
            total = rng.randint(5, 70)
            count = rng.randint(0, 14)
            positions = rng.sample(range(1, total), min(count, total - 1)) if total > 1 else []
            prices = [rng.randint(1, 9) for _ in positions]
            expected = dp_min_cost(positions, prices, total, tank)
            stations = [Stn(float(p), float(c)) for p, c in zip(positions, prices, strict=True)]
            if expected == math.inf:
                infeasible += 1
                with self.assertRaises(NoReachableStationError, msg=f"seed {seed}"):
                    plan_fuel_stops(stations, total, range_miles=tank, mpg=1)
            else:
                feasible += 1
                plan = plan_fuel_stops(stations, total, range_miles=tank, mpg=1)
                self.assertAlmostEqual(plan.total_cost, expected, places=6, msg=f"seed {seed}")
        self.assertGreater(feasible, 50)
        self.assertGreater(infeasible, 10)
