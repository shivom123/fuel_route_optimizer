"""In-memory station index: find fuel stations along a route corridor fast."""

import threading
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from scipy.spatial import cKDTree

from . import geo

if TYPE_CHECKING:
    from routing.models import FuelStationQuerySet


@dataclass(frozen=True)
class RouteStation:
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    lat: float
    lng: float
    price: float
    mile_marker: float  # distance from route start, in road miles
    off_route_miles: float  # straight-line distance from the route


class StationIndex:
    """All stations as numpy arrays plus a parallel list of text fields."""

    def __init__(self, records: Sequence[tuple]):
        """records: (opis_id, name, address, city, state, lat, lng, price) tuples."""
        n = len(records)
        self.opis_ids = np.array([r[0] for r in records], dtype=np.int64)
        self.lats = np.array([r[5] for r in records], dtype=float)
        self.lngs = np.array([r[6] for r in records], dtype=float)
        self.prices = np.array([r[7] for r in records], dtype=float)
        self.text = [(r[1], r[2], r[3], r[4]) for r in records]  # name, address, city, state
        self.vectors = geo.to_unit_vectors(self.lats, self.lngs) if n else np.empty((0, 3))

    @classmethod
    def from_queryset(cls, qs: "FuelStationQuerySet") -> "StationIndex":
        """Build from a FuelStation queryset with a single query."""
        rows = qs.index_rows()
        return cls([(o, nm, a, c, s, la, ln, float(p)) for o, nm, a, c, s, la, ln, p in rows])

    @classmethod
    def from_db(cls) -> "StationIndex":
        """Build from every FuelStation row."""
        from routing.models import FuelStation

        return cls.from_queryset(FuelStation.objects.all())

    def __len__(self) -> int:
        return len(self.opis_ids)

    def stations_near_route(
        self,
        points: np.ndarray,
        cum_miles: np.ndarray,
        corridor_miles: float,
        sample_step_miles: float = 1.0,
    ) -> list[RouteStation]:
        """Stations within the corridor of a route, sorted by mile marker then price.

        Only ~1 route point per sample_step_miles is indexed, so a station's
        mile_marker is accurate to about half a step and off_route_miles can
        exceed the corridor by that much.
        """
        if len(self) == 0 or len(points) == 0:
            return []
        idx = geo.sample_indices(cum_miles, sample_step_miles)
        sampled = points[idx]
        sampled_miles = cum_miles[idx]
        tree = cKDTree(geo.to_unit_vectors(sampled[:, 0], sampled[:, 1]))
        bound = geo.miles_to_chord(corridor_miles + sample_step_miles / 2)
        chords, nearest = tree.query(self.vectors, k=1, distance_upper_bound=bound)
        hits = np.flatnonzero(np.isfinite(chords))
        if hits.size == 0:
            return []
        miles = sampled_miles[nearest[hits]]
        off = 2 * geo.EARTH_RADIUS_MILES * np.arcsin(np.clip(chords[hits] / 2, 0.0, 1.0))
        order = np.lexsort((self.prices[hits], miles))
        result = []
        for k in order:
            i = int(hits[k])
            name, address, city, state = self.text[i]
            result.append(
                RouteStation(
                    opis_id=int(self.opis_ids[i]),
                    name=name,
                    address=address,
                    city=city,
                    state=state,
                    lat=float(self.lats[i]),
                    lng=float(self.lngs[i]),
                    price=float(self.prices[i]),
                    mile_marker=float(miles[k]),
                    off_route_miles=float(off[k]),
                )
            )
        return result


# Built lazily on first use, never in AppConfig.ready(): Django warns about
# database access during app initialisation (and it would break migrate/test).
_index: StationIndex | None = None
_lock = threading.Lock()


def get_station_index() -> StationIndex:
    """Shared index, loaded from the DB once and kept in memory.

    An empty index is returned but not cached, so loading stations later
    is picked up without a restart.
    """
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                loaded = StationIndex.from_db()
                if len(loaded) == 0:
                    return loaded
                _index = loaded
    return _index


def clear_station_index_cache() -> None:
    """Drop the cached index so the next call reloads from the DB."""
    global _index
    with _lock:
        _index = None
