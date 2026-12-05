"""Orchestrates a route request: resolve places, route, find stations, plan fuel."""

import copy
import hashlib
import re
import time
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.cache import cache

from . import geo
from .optimizer import NoReachableStationError, plan_fuel_stops
from .ors_client import (
    ORSClient,
    ORSConfigError,
    ORSError,
    ORSNotFound,
    ORSQuotaExceeded,
    ORSRouteError,
    ORSUnavailable,
    get_ors_client,
)
from .station_index import StationIndex, get_station_index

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


def _translate_ors_error(exc: ORSError, query: str | None = None) -> PlannerError:
    """The single place ORS failures become planner errors."""
    if isinstance(exc, ORSNotFound):
        return LocationNotFoundError(
            f"Could not find a location for '{query}'." if query else str(exc)
        )
    if isinstance(exc, ORSRouteError):
        return RouteNotPossibleError(f"No drivable route found: {exc}")
    if isinstance(exc, ORSQuotaExceeded):
        return RoutingQuotaError("The routing service quota was exceeded. Try again later.")
    if isinstance(exc, ORSUnavailable):
        return RoutingUnavailableError(
            "The routing service is temporarily unavailable. Try again shortly."
        )
    if isinstance(exc, ORSConfigError):
        return RoutingConfigError("Routing is not configured on the server.")  # never leak details
    return RoutingUnavailableError("The routing service failed.")


def _round_point(lat: float, lng: float) -> dict:
    return {"lat": round(lat, 5), "lng": round(lng, 5)}


class RoutePlanner:
    def __init__(self, client=None, index=None):
        self._client = client
        self._index = index

    @property
    def client(self) -> ORSClient:
        """The injected client, or the shared one from settings."""
        return self._client or get_ors_client()

    @property
    def index(self) -> StationIndex:
        """The injected index, or the shared one loaded from the DB."""
        return self._index if self._index is not None else get_station_index()

    def plan(self, start: str, finish: str, corridor_miles: float) -> dict:
        """Return the full route + fuel plan response for a start/finish pair."""
        t0 = time.perf_counter()
        calls = [0]

        def elapsed() -> float:
            return round((time.perf_counter() - t0) * 1000, 1)

        plan_key = "plan:v1:" + _digest(_normalize(start), _normalize(finish), corridor_miles)
        cached = cache.get(plan_key)
        if cached is not None:
            result = copy.deepcopy(cached)
            result["meta"].update(cached=True, external_api_calls=0, elapsed_ms=elapsed())
            return result

        index = self.index
        if len(index) == 0:
            raise StationsNotLoadedError(
                "No fuel stations are loaded. Run: python manage.py load_stations"
            )

        try:
            origin = self._resolve_location(start, calls)
            destination = self._resolve_location(finish, calls)
            if (
                geo.haversine_miles(origin.lat, origin.lng, destination.lat, destination.lng)
                < SAME_POINT_MILES
            ):
                raise InvalidLocationError("Start and finish are the same place.")
            calls[0] += 1
            route = self.client.directions(
                (origin.lat, origin.lng), (destination.lat, destination.lng)
            )
        except ORSError as exc:
            raise _translate_ors_error(exc) from exc

        cum = geo.scale_to_total(geo.cumulative_miles(route.points), route.distance_miles)
        stations, plan, used = self._plan_fuel(index, route, cum, corridor_miles)

        result = self._build_response(origin, destination, route, cum, stations, plan, used)
        result["meta"].update(external_api_calls=calls[0], cached=False, elapsed_ms=elapsed())
        cache.set(plan_key, result, settings.ROUTE_CACHE_SECONDS)
        return copy.deepcopy(result)

    def _plan_fuel(self, index, route, cum, corridor_miles):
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

    def _resolve_location(self, text: str, calls: list) -> ResolvedLocation:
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
                    calls[0] += 1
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
        self, origin, destination, route, cum, stations, plan, corridor_used
    ) -> dict:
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
        for order, stop in enumerate(plan.stops, start=1):
            st = stop.station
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
                "cost": round(stop.cost, 2),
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
            "total_fuel_cost": round(plan.total_cost, 2),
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
    def _point_feature(lat: float, lng: float, properties: dict) -> dict:
        return {
            "type": "Feature",
            "properties": properties,
            "geometry": {"type": "Point", "coordinates": [round(lng, 5), round(lat, 5)]},
        }


def get_route_planner() -> RoutePlanner:
    """Planner used by the views (client and index are resolved lazily)."""
    return RoutePlanner()
