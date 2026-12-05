"""Thin OpenRouteService client: geocoding and driving directions.

Our code uses (lat, lng); ORS uses [lng, lat], converted only in this module.
The client keeps no call counters and never retries (latency matters).
"""

import logging
import time
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import polyline
import requests
from requests.adapters import HTTPAdapter

logger = logging.getLogger(__name__)

PLACEHOLDER_KEY = "your-openrouteservice-key"
GEOCODE_PATH = "/pelias/v1/search"
DIRECTIONS_PATH = "/openrouteservice/v2/directions/driving-car"
# City centroids often fall in parks, mountains or water (ORS's default snap
# radius is only 350 m, which failed for El Paso). 5 km is generous for a city
# but still fails loudly for a point in the middle of nowhere.
SNAP_RADIUS_METERS = 5000


class ORSError(Exception):
    """Base class for all OpenRouteService failures."""


class ORSConfigError(ORSError):
    """Missing or rejected API key."""


class ORSQuotaExceeded(ORSError):
    """Rate limit or quota exhausted."""


class ORSNotFound(ORSError):
    """Geocoding found nothing."""


class ORSRouteError(ORSError):
    """ORS could not build the route (message comes from ORS)."""


class ORSUnavailable(ORSError):
    """Timeout, connection problem, 5xx or unreadable response."""


@dataclass(frozen=True)
class GeocodeResult:
    label: str
    lat: float
    lng: float


@dataclass(frozen=True)
class RouteResult:
    distance_miles: float
    duration_hours: float
    points: np.ndarray  # (N, 2) of (lat, lng)


def _error_message(response) -> str:
    """Best-effort human message from an ORS/Pelias error body."""
    try:
        body = response.json()
    except ValueError:
        return (response.text or "")[:200] or f"HTTP {response.status_code}"
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            code, message = error.get("code"), error.get("message", "")
            return f"{message} (ORS error {code})" if code else str(message)
        if error:
            return str(error)
        errors = (body.get("geocoding") or {}).get("errors")
        if errors:
            return "; ".join(map(str, errors))
    return f"HTTP {response.status_code}"


class ORSClient:
    def __init__(self, api_key: str, base_url: str, timeout: float, session=None):
        api_key = (api_key or "").strip()
        if not api_key or api_key == PLACEHOLDER_KEY:
            raise ORSConfigError("ORS_API_KEY is not set. Add your OpenRouteService key to .env.")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        if session is None:
            session = requests.Session()
            adapter = HTTPAdapter(pool_connections=4, pool_maxsize=10)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
        session.headers["Authorization"] = api_key
        self.session = session

    def geocode(self, text: str) -> GeocodeResult:
        """Geocode free text to the best US match."""
        data = self._request(
            "GET",
            GEOCODE_PATH,
            params={"text": text, "boundary.country": "US", "size": 1},
            client_error=ORSNotFound,
        )
        features = data.get("features") or []
        if not features:
            raise ORSNotFound(f"No location found for '{text}'.")
        try:
            lng, lat = features[0]["geometry"]["coordinates"][:2]
            label = features[0]["properties"].get("label") or text
        except (KeyError, TypeError, ValueError) as exc:
            raise ORSUnavailable("Unexpected geocoding response from ORS.") from exc
        return GeocodeResult(label=label, lat=float(lat), lng=float(lng))

    def directions(self, start: tuple[float, float], end: tuple[float, float]) -> RouteResult:
        """Driving route between two (lat, lng) points."""
        body = {
            "coordinates": [[start[1], start[0]], [end[1], end[0]]],
            "units": "mi",
            "instructions": False,
            "geometry": True,
            "radiuses": [SNAP_RADIUS_METERS, SNAP_RADIUS_METERS],
        }
        data = self._request("POST", DIRECTIONS_PATH, json=body, client_error=ORSRouteError)
        try:
            route = data["routes"][0]
            points = np.array(polyline.decode(route["geometry"]), dtype=float).reshape(-1, 2)
            return RouteResult(
                distance_miles=float(route["summary"]["distance"]),
                duration_hours=float(route["summary"]["duration"]) / 3600,
                points=points,
            )
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ORSRouteError("ORS returned a route we could not read.") from exc

    def _request(self, method: str, path: str, client_error=ORSError, **kwargs) -> dict:
        """Send a request; time it, map errors to ORSError subclasses, parse JSON."""
        started = time.perf_counter()
        try:
            response = self.session.request(
                method, self.base_url + path, timeout=self.timeout, **kwargs
            )
        except requests.RequestException as exc:
            elapsed = (time.perf_counter() - started) * 1000
            logger.info(
                "ORS %s %s failed (%s) in %.0f ms", method, path, type(exc).__name__, elapsed
            )
            raise ORSUnavailable("OpenRouteService did not respond in time.") from exc
        elapsed = (time.perf_counter() - started) * 1000
        status = response.status_code
        logger.info("ORS %s %s -> %s in %.0f ms", method, path, status, elapsed)

        if status >= 500:
            raise ORSUnavailable(f"OpenRouteService is unavailable (HTTP {status}).")
        if status == 429:
            raise ORSQuotaExceeded("OpenRouteService rate limit or quota exceeded.")
        if status == 401:
            raise ORSConfigError("OpenRouteService rejected the API key.")
        if status == 403:
            text = (response.text or "").lower()
            if "quota" in text or "limit" in text:
                raise ORSQuotaExceeded("OpenRouteService quota exceeded.")
            raise ORSConfigError("OpenRouteService denied access for this API key.")
        if status >= 400:
            raise client_error(_error_message(response))
        try:
            data = response.json()
        except ValueError as exc:
            raise ORSUnavailable("OpenRouteService returned invalid JSON.") from exc
        if not isinstance(data, dict):
            raise ORSUnavailable("OpenRouteService returned an unexpected response.")
        return data


@lru_cache(maxsize=1)
def get_ors_client() -> ORSClient:
    """Shared client built from settings (clear with get_ors_client.cache_clear())."""
    from django.conf import settings

    return ORSClient(settings.ORS_API_KEY, settings.ORS_BASE_URL, settings.ORS_TIMEOUT_SECONDS)
