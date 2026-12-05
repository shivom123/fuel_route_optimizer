"""Geometry helpers for routes. Coordinates are always (lat, lng) in degrees."""

import math
import re

import numpy as np

EARTH_RADIUS_MILES = 3958.8

_LATLNG_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


def haversine_miles(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in miles between two points."""
    return float(
        haversine_miles_array(
            np.array([lat1]), np.array([lng1]), np.array([lat2]), np.array([lng2])
        )[0]
    )


def haversine_miles_array(
    lats1: np.ndarray, lngs1: np.ndarray, lats2: np.ndarray, lngs2: np.ndarray
) -> np.ndarray:
    """Vectorised haversine distance in miles (inputs broadcast together)."""
    phi1, phi2 = np.radians(lats1), np.radians(lats2)
    dphi = phi2 - phi1
    dlmb = np.radians(lngs2) - np.radians(lngs1)
    a = np.sin(dphi / 2) ** 2 + np.cos(phi1) * np.cos(phi2) * np.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def cumulative_miles(points: np.ndarray) -> np.ndarray:
    """Running distance along an (N, 2) lat/lng path; starts at 0.0."""
    cum = np.zeros(len(points))
    if len(points) > 1:
        segments = haversine_miles_array(
            points[:-1, 0], points[:-1, 1], points[1:, 0], points[1:, 1]
        )
        cum[1:] = np.cumsum(segments)
    return cum


def scale_to_total(cum: np.ndarray, total_miles: float) -> np.ndarray:
    """Rescale cumulative miles so the last value equals the road distance."""
    if len(cum) == 0 or cum[-1] <= 0:
        return cum.copy()
    scaled = cum * (total_miles / cum[-1])
    scaled[-1] = total_miles  # remove float error
    return scaled


def sample_indices(cum: np.ndarray, step_miles: float = 1.0) -> np.ndarray:
    """Indices roughly step_miles apart (at least, except the final one).

    Always includes the first and last index. Uses binary search per pick, so
    it is fast even for 20k+ points.
    """
    n = len(cum)
    if n == 0:
        return np.array([], dtype=int)
    picked = [0]
    while True:
        nxt = int(np.searchsorted(cum, cum[picked[-1]] + step_miles, side="left"))
        if nxt >= n:
            break
        picked.append(nxt)
    if picked[-1] != n - 1:
        picked.append(n - 1)
    return np.array(picked, dtype=int)


def to_unit_vectors(lats: np.ndarray, lngs: np.ndarray) -> np.ndarray:
    """Points on the unit sphere, shape (N, 3), for KD-tree lookups."""
    phi, lmb = np.radians(lats), np.radians(lngs)
    return np.column_stack((np.cos(phi) * np.cos(lmb), np.cos(phi) * np.sin(lmb), np.sin(phi)))


def miles_to_chord(miles: float) -> float:
    """Straight-line (chord) length on the unit sphere for a surface distance."""
    return 2 * math.sin(miles / (2 * EARTH_RADIUS_MILES))


def parse_latlng(text: str) -> tuple[float, float] | None:
    """Parse "lat,lng". None if not a coordinate pair; ValueError if out of range."""
    match = _LATLNG_RE.match(text or "")
    if not match:
        return None
    lat, lng = float(match.group(1)), float(match.group(2))
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise ValueError(f"Coordinates out of range: lat {lat}, lng {lng}")
    return lat, lng


def is_in_usa(lat: float, lng: float) -> bool:
    """Rough bounding boxes for contiguous US, Alaska and Hawaii (approximate).

    The contiguous box also covers parts of Canada, so two small boxes with no
    US land are carved out: southern Ontario (north of Lake Ontario) and the
    Ottawa-Montreal area (north of the NY/VT border).
    """
    if 43.6 <= lat <= 46.0 and -80.5 <= lng <= -76.8:
        return False
    if 45.1 <= lat <= 47.0 and -76.8 <= lng <= -73.0:
        return False
    return (
        (24.4 <= lat <= 49.5 and -125.0 <= lng <= -66.9)
        or (51.0 <= lat <= 71.5 and -180.0 <= lng <= -129.9)
        or (18.9 <= lat <= 22.3 and -160.3 <= lng <= -154.8)
    )
