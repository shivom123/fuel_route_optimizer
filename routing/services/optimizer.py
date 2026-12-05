"""Greedy fuel-stop planner. Pure Python, no Django.

Fuel is tracked in miles of range. The trip starts with a full tank, which is
free; the start is a virtual node (mile 0, price 0).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

EPS = 1e-6


@dataclass(frozen=True)
class FuelStop:
    station: Any
    mile_marker: float
    price: float
    gallons: float
    cost: float
    fuel_on_arrival_miles: float  # range left when arriving at this stop


@dataclass(frozen=True)
class FuelPlan:
    stops: list[FuelStop]
    total_miles: float
    total_gallons: float
    total_cost: float
    note: str | None


class NoReachableStationError(Exception):
    """The vehicle cannot reach any station (or the finish) from at_mile."""

    def __init__(self, at_mile: float, gap_miles: float | None = None, range_miles: float = 500.0):
        self.at_mile = at_mile
        self.gap_miles = gap_miles
        self.range_miles = range_miles
        super().__init__(f"No fuel station within {range_miles:g} miles after mile {at_mile:.1f}.")


def plan_fuel_stops(
    stations: Sequence[Any], total_miles: float, range_miles: float = 500.0, mpg: float = 10.0
) -> FuelPlan:
    """Cheapest fuel plan for a route; stations need .mile_marker and .price."""
    if total_miles < 0 or range_miles <= 0 or mpg <= 0:
        raise ValueError("total_miles must be >= 0; range_miles and mpg must be > 0.")

    # One station per mile marker (the cheaper), only strictly inside the route.
    by_mile: dict[float, Any] = {}
    for s in stations:
        if 0 < s.mile_marker < total_miles and (
            s.mile_marker not in by_mile or s.price < by_mile[s.mile_marker].price
        ):
            by_mile[s.mile_marker] = s
    ahead = [by_mile[m] for m in sorted(by_mile)]

    stops: list[FuelStop] = []
    mile, price, fuel, station = 0.0, 0.0, float(range_miles), None
    arrival_fuel = fuel
    while True:
        remaining = total_miles - mile
        if remaining <= fuel + EPS:
            break
        candidates = [s for s in ahead if mile < s.mile_marker <= mile + range_miles + EPS]
        cheaper = next((s for s in candidates if s.price < price - EPS), None)
        if cheaper is not None:
            buy, target = max(0.0, (cheaper.mile_marker - mile) - fuel), cheaper
        elif remaining <= range_miles + EPS:
            buy, target = remaining - fuel, None  # last leg: just enough to finish
        elif candidates:
            cheapest = min(s.price for s in candidates)
            target = [s for s in candidates if s.price <= cheapest + EPS][-1]  # tie -> farthest
            buy = range_miles - fuel  # no cheaper fuel in reach: fill up
        else:
            beyond = next((s for s in ahead if s.mile_marker > mile), None)
            gap = (beyond.mile_marker if beyond else total_miles) - mile
            raise NoReachableStationError(mile, gap, range_miles)

        if station is not None and buy > EPS:
            gallons = buy / mpg
            stops.append(FuelStop(station, mile, price, gallons, gallons * price, arrival_fuel))
        fuel += buy
        if target is None:
            break
        fuel = max(0.0, fuel - (target.mile_marker - mile))
        mile, price, station, arrival_fuel = target.mile_marker, target.price, target, fuel

    total_gallons = sum(s.gallons for s in stops)
    total_cost = sum(s.cost for s in stops)
    note = (
        "Route is within the vehicle range; no fuel stop needed."
        if total_miles <= range_miles + EPS
        else None
    )
    return FuelPlan(stops, float(total_miles), total_gallons, total_cost, note)
