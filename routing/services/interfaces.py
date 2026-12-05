"""Protocols for the planner's dependencies, so tests and callers can swap them."""

from typing import Protocol

import numpy as np

from .ors_client import GeocodeResult, RouteResult
from .station_index import RouteStation


class RoutingProvider(Protocol):
    """Geocoding and driving directions (ORSClient implements this)."""

    def geocode(self, text: str) -> GeocodeResult: ...

    def directions(self, start: tuple[float, float], end: tuple[float, float]) -> RouteResult: ...


class StationFinder(Protocol):
    """Finds fuel stations near a route (StationIndex implements this)."""

    def __len__(self) -> int: ...

    def stations_near_route(
        self, points: np.ndarray, cum_miles: np.ndarray, corridor_miles: float
    ) -> list[RouteStation]: ...
