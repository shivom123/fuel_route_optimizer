"""Orchestrates a route request: resolve places, route, find stations, plan fuel."""

import hashlib
import re
import time
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import numpy as np
from django.conf import settings
from django.core.cache import cache

from . import geo
from .interfaces import RoutingProvider, StationFinder
from .optimizer import FuelPlan, NoReachableStationError, plan_fuel_stops
from .ors_client import (
    ORSConfigError,
    ORSError,
    ORSNotFound,
    ORSQuotaExceeded,
    ORSRouteError,
    ORSUnavailable,
    RouteResult,
    get_ors_client,
)
from .station_index import RouteStation, get_station_index

SAME_POINT_MILES = 0.1
ROUTE_SAMPLE_MILES = 1.0  # spacing of the route line returned to clients and the station search
# Geocoding is restricted to the US, so "Toronto, ON" would quietly match
# Toronto, Ohio. Reject text that ends in a Canadian province code or country.
NON_US_SUFFIX = re.compile(
    r"(?:^|[,\s])(?:AB|BC|MB|NB|NL|NS|NT|NU|ON|PE|QC|SK|YT|CANADA|MEXICO)\s*$", re.IGNORECASE
)


class PlannerError(Exception):
    code = "planner_error"
    http_status = 400


class InvalidLocationError(PlannerError):
    code, http_status = "invalid_location", 400


class LocationOutsideUSAError(PlannerError):
    code, http_status = "location_outside_usa", 400


class LocationNotFoundError(PlannerError):
    code, http_status = "location_not_found", 400


class RouteNotPossibleError(PlannerError):
    code, http_status = "route_not_possible", 422


class NoFuelCoverageError(PlannerError):
    code, http_status = "no_fuel_coverage", 422


class RoutingQuotaError(PlannerError):
    code, http_status = "routing_quota_exceeded", 429


class RoutingUnavailableError(PlannerError):
    code, http_status = "routing_unavailable", 502


class RoutingConfigError(PlannerError):
    code, http_status = "routing_not_configured", 500


class StationsNotLoadedError(PlannerError):
    code, http_status = "stations_not_loaded", 503


@dataclass(frozen=True)
class ResolvedLocation:
    query: str
    label: str
    lat: float
    lng: float


def _normalize(text: str) -> str:
    return " ".join(text.lower().split())


def _digest(*parts: Any) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()


# ORS failure -> (planner error, message template). Templates may use {query}
# (the text being geocoded) and {detail} (ORS's own message).
_ORS_ERROR_MAP: dict[type[ORSError], tuple[type[PlannerError], str]] = {
    ORSNotFound: (LocationNotFoundError, "Could not find a location for '{query}'."),
    ORSRouteError: (RouteNotPossibleError, "No drivable route found: {detail}"),
    ORSQuotaExceeded: (
        RoutingQuotaError,
        "The routing service quota was exceeded. Try again later.",
    ),
    ORSUnavailable: (
        RoutingUnavailableError,
        "The routing service is temporarily unavailable. Try again shortly.",
    ),
    # Never leak configuration details to API clients.
    ORSConfigError: (RoutingConfigError, "Routing is not configured on the server."),
}


def _translate_ors_error(exc: ORSError, query: str | None = None) -> PlannerError:
    """The single place ORS failures become planner errors."""
    for ors_class, (planner_class, template) in _ORS_ERROR_MAP.items():
        if isinstance(exc, ors_class):
            return planner_class(
                template.format(query=query if query is not None else exc, detail=exc)
            )
    return RoutingUnavailableError("The routing service failed.")


@dataclass
class _PlanContext:
    """Per-request timer and counter of external API calls (never shared state)."""

    started: float = field(default_factory=time.perf_counter)
    external_calls: int = 0

    def elapsed_ms(self) -> float:
        return round((time.perf_counter() - self.started) * 1000, 1)


CENT = Decimal("0.01")


def _money(value: Decimal) -> Decimal:
    """Round to whole cents, halves up."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _round_point(lat: float, lng: float) -> dict[str, float]:
    return {"lat": round(lat, 5), "lng": round(lng, 5)}


class RoutePlanner:
    def __init__(self, client: RoutingProvider | None = None, index: StationFinder | None = None):
        self._client = client
        self._index = index

    @property
    def client(self) -> RoutingProvider:
        """The injected client, or the shared one from settings."""
        return self._client or get_ors_client()

    @property
    def index(self) -> StationFinder:
        """The injected index, or the shared one loaded from the DB."""
        return self._index if self._index is not None else get_station_index()

    def plan(self, start: str, finish: str, corridor_miles: float) -> dict:
        """Return the full route + fuel plan response for a start/finish pair."""
        ctx = _PlanContext()

        plan_key = "plan:v1:" + _digest(_normalize(start), _normalize(finish), corridor_miles)
        # Cache backends (LocMem, Redis) pickle values, so get() returns a private
        # copy and set() stores a snapshot: we can mutate or return without copying.
        result = cache.get(plan_key)
        if result is not None:
            result["meta"].update(cached=True, external_api_calls=0, elapsed_ms=ctx.elapsed_ms())
            return result

        index = self.index
        if len(index) == 0:
            raise StationsNotLoadedError(
                "No fuel stations are loaded. Run: python manage.py load_stations"
            )

        try:
            origin = self._resolve_location(start, ctx)
            destination = self._resolve_location(finish, ctx)
            if (
                geo.haversine_miles(origin.lat, origin.lng, destination.lat, destination.lng)
                < SAME_POINT_MILES
            ):
                raise InvalidLocationError("Start and finish are the same place.")
            ctx.external_calls += 1
            route = self.client.directions(
                (origin.lat, origin.lng), (destination.lat, destination.lng)
            )
        except ORSError as exc:
            raise _translate_ors_error(exc) from exc

        cum = geo.scale_to_total(geo.cumulative_miles(route.points), route.distance_miles)
        stations, plan, used = self._plan_fuel(index, route, cum, corridor_miles)

        result = self._build_response(origin, destination, route, cum, stations, plan, used)
        result["meta"].update(
            external_api_calls=ctx.external_calls, cached=False, elapsed_ms=ctx.elapsed_ms()
        )
        cache.set(plan_key, result, settings.ROUTE_CACHE_SECONDS)
        return result

    def _plan_fuel(
        self, index: StationFinder, route: RouteResult, cum: np.ndarray, corridor_miles: float
    ) -> tuple[list[RouteStation], FuelPlan, float]:
        """Plan stops, retrying once with the widest corridor if coverage fails."""
        used = corridor_miles
        for attempt in (0, 1):
            stations = index.stations_near_route(route.points, cum, used)
            try:
                plan = plan_fuel_stops(
                    stations,
                    route.distance_miles,
                    settings.VEHICLE_RANGE_MILES,
                    settings.VEHICLE_MPG,
                )
                return stations, plan, used
            except NoReachableStationError as exc:
                if attempt == 0 and used < settings.MAX_CORRIDOR_MILES:
                    used = settings.MAX_CORRIDOR_MILES
                    continue
                raise NoFuelCoverageError(
                    f"{exc} (searched {used:g} miles either side of the route)"
                ) from exc

    def _resolve_location(self, text: str, ctx: _PlanContext) -> ResolvedLocation:
        """Coordinates are used as is; place names are geocoded (and cached)."""
        try:
            parsed = geo.parse_latlng(text)
        except ValueError as exc:
            raise InvalidLocationError(str(exc)) from exc
        if parsed:
            lat, lng = parsed
            label = f"{lat:.5f}, {lng:.5f}"
        else:
            if NON_US_SUFFIX.search(text):
                raise LocationOutsideUSAError(
                    f"'{text}' is outside the USA. Only US locations are supported."
                )
            key = "geo:v1:" + _digest(_normalize(text))
            hit = cache.get(key)
            if hit is None:
                try:
                    ctx.external_calls += 1
                    found = self.client.geocode(text)
                except ORSNotFound as exc:
                    raise _translate_ors_error(exc, text) from exc
                hit = {"label": found.label, "lat": found.lat, "lng": found.lng}
                cache.set(key, hit, settings.GEOCODE_CACHE_SECONDS)
            label, lat, lng = hit["label"], hit["lat"], hit["lng"]
        if not geo.is_in_usa(lat, lng):
            raise LocationOutsideUSAError(
                f"'{text}' is outside the USA. Only US locations are supported."
            )
        return ResolvedLocation(text, label, lat, lng)

    def _build_response(
        self,
        origin: ResolvedLocation,
        destination: ResolvedLocation,
        route: RouteResult,
        cum: np.ndarray,
        stations: list[RouteStation],
        plan: FuelPlan,
        corridor_used: float,
    ) -> dict[str, Any]:
        """Assemble the JSON-serialisable response dict (without timing meta)."""
        idx = geo.sample_indices(cum, ROUTE_SAMPLE_MILES)
        line = [[round(float(lng), 5), round(float(lat), 5)] for lat, lng in route.points[idx]]

        def place(loc: ResolvedLocation) -> dict:
            return {"query": loc.query, "label": loc.label, **_round_point(loc.lat, loc.lng)}

        stops, features = (
            [],
            [
                {
                    "type": "Feature",
                    "properties": {"kind": "route"},
                    "geometry": {"type": "LineString", "coordinates": line},
                },
                self._point_feature(
                    origin.lat, origin.lng, {"kind": "start", "name": origin.label}
                ),
                self._point_feature(
                    destination.lat, destination.lng, {"kind": "finish", "name": destination.label}
                ),
            ],
        )
        total_cost = Decimal(0)
        for order, stop in enumerate(plan.stops, start=1):
            st = stop.station
            # The optimizer works in floats; money is computed in Decimal here. Cost uses
            # the unrounded gallons, and the total is the sum of the rounded stop costs.
            cost = _money(Decimal(repr(stop.gallons)) * Decimal(f"{stop.price:.3f}"))
            total_cost += cost
            item = {
                "order": order,
                "opis_id": st.opis_id,
                "name": st.name,
                "address": st.address,
                "city": st.city,
                "state": st.state,
                **_round_point(st.lat, st.lng),
                "mile_marker": round(stop.mile_marker, 1),
                "off_route_miles": round(st.off_route_miles, 1),
                "price_per_gallon": round(stop.price, 3),
                "gallons": round(stop.gallons, 2),
                "cost": float(cost),
                "fuel_on_arrival_miles": round(stop.fuel_on_arrival_miles, 1),
            }
            stops.append(item)
            features.append(
                self._point_feature(
                    st.lat,
                    st.lng,
                    {
                        "kind": "fuel_stop",
                        "order": order,
                        "name": st.name,
                        "price": item["price_per_gallon"],
                        "gallons": item["gallons"],
                        "cost": item["cost"],
                    },
                )
            )
        return {
            "start": place(origin),
            "finish": place(destination),
            "total_distance_miles": round(route.distance_miles, 1),
            "estimated_duration_hours": round(route.duration_hours, 2),
            "total_gallons_purchased": round(plan.total_gallons, 2),
            "total_fuel_cost": float(total_cost),
            "currency": "USD",
            "vehicle": {
                "range_miles": settings.VEHICLE_RANGE_MILES,
                "mpg": settings.VEHICLE_MPG,
                "starts_with_full_tank": True,
            },
            "fuel_stops": stops,
            "note": plan.note,
            "route": {"type": "FeatureCollection", "features": features},
            "meta": {
                "corridor_miles_used": corridor_used,
                "stations_in_corridor": len(stations),
                "route_points_returned": len(line),
            },
        }

    @staticmethod
    def _point_feature(lat: float, lng: float, properties: dict[str, Any]) -> dict[str, Any]:
        """GeoJSON Point feature (coordinates are [lng, lat])."""
        return {
            "type": "Feature",
            "properties": properties,
            "geometry": {"type": "Point", "coordinates": [round(lng, 5), round(lat, 5)]},
        }


def get_route_planner() -> RoutePlanner:
    """Planner used by the views (client and index are resolved lazily)."""
    return RoutePlanner()
