"""Clean, dedupe and geocode the raw fuel price CSV.

Pure functions only; the sole Django usage is ``save_stations``. Station
coordinates come from Census Gazetteer centroids (places, then county
subdivisions), with a cached Nominatim lookup as the last resort.
"""

import csv
import json
import re
import time
import unicodedata
from collections.abc import Callable, Iterable
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

CANADA = {"AB", "BC", "MB", "NB", "NS", "ON", "QC", "SK", "YT"}
LAT_RANGE = (18, 72)
LNG_RANGE = (-180, -65)

STATE_NAMES = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "DC": "District of Columbia",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
}


# --- text cleaning / normalisation -------------------------------------------


def clean(value: object) -> str:
    """Strip and collapse runs of whitespace."""
    return " ".join(str(value or "").split())


DIRECTIONS = {"n": "north", "s": "south", "e": "east", "w": "west"}  # leading word only
ABBREVIATIONS = {"st": "saint", "ste": "sainte", "ft": "fort", "mt": "mount", "pt": "point"}

# Longest first so "city and borough" wins over "city".
TYPE_WORDS = [
    "city and borough",
    "charter township",
    "township",
    "municipality",
    "plantation",
    "village",
    "borough",
    "town",
    "city",
    "cdp",
    "ccd",
    "comunidad",
    "urbana",
    "barrio",
]
GOVERNMENT_SUFFIX = re.compile(
    r"\s+(unified|metropolitan|metro|consolidated|urban county)?\s*government$"
)
INCORPORATED = {"city", "town", "village", "borough", "city and borough", "municipality"}


def _strip_type(s):
    s = GOVERNMENT_SUFFIX.sub("", s)
    for word in TYPE_WORDS:
        if s.endswith(" " + word):
            return s[: -len(word) - 1]
    return s


def normalize_name(name: str, strip_type: bool = True) -> str:
    """Lowercase, drop punctuation, expand abbreviations, strip one type word.

    Applied to both CSV cities and Gazetteer names so they meet in the middle.
    """
    s = (
        unicodedata.normalize("NFKD", clean(name)).encode("ascii", "ignore").decode()
    )  # "Cañon" -> "Canon"
    s = s.lower().replace("&", " and ")
    s = re.sub(r"\([^)]*\)", " ", s)  # "(balance)"
    s = re.sub(r"[.'’,]", "", s)
    s = re.sub(r"[-/]", " ", s)
    s = clean(s)
    if strip_type:
        s = _strip_type(s) or s
    words = [ABBREVIATIONS.get(w, w) for w in s.split()]
    if len(words) > 1:
        words[0] = DIRECTIONS.get(words[0], words[0])
    s = " ".join(words)
    # Join spaced prefixes so "Mc Kinney"/"McKinney" and "De Witt"/"DeWitt" agree.
    return re.sub(r"^(mc|de|la|du|le) (?=[a-z])", r"\1", s)


def name_candidates(city: str) -> list[str]:
    """Keys to try for a CSV city: with its type word kept, then stripped.

    Keeps "Union City" from collapsing into "Union" when the Gazetteer has both.
    """
    full, stripped = normalize_name(city, strip_type=False), normalize_name(city)
    return [full] if full == stripped else [full, stripped]


# --- CSV ----------------------------------------------------------------------


def read_csv(path: str | Path) -> list[dict[str, str]]:
    """Read the fuel price CSV with every key and value cleaned."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [{clean(k): clean(v) for k, v in row.items()} for row in csv.DictReader(f)]


def to_price(value: str | None) -> Decimal | None:
    """Parse a positive price to 3 decimals, or None if missing/invalid."""
    try:
        price = Decimal(value)
    except (InvalidOperation, TypeError):
        return None
    return price.quantize(Decimal("0.001")) if price > 0 else None


def filter_and_dedupe(rows: Iterable[dict[str, str]]) -> tuple[int, dict[int, dict[str, Any]]]:
    """Drop Canada and bad prices, keep the lowest price per OPIS id.

    Returns (us_row_count, stations_by_opis_id).
    """
    us_rows, stations = 0, {}
    for row in rows:
        state = row.get("State", "").upper()
        price = to_price(row.get("Retail Price"))
        if (
            not state
            or state in CANADA
            or price is None
            or not row.get("OPIS Truckstop ID", "").isdigit()
        ):
            continue
        us_rows += 1
        opis_id = int(row["OPIS Truckstop ID"])
        current = stations.get(opis_id)
        if current is None or price < current["price"]:
            stations[opis_id] = {
                "opis_id": opis_id,
                "name": row.get("Truckstop Name", ""),
                "address": row.get("Address", ""),
                "city": row.get("City", ""),
                "state": state,
                "price": price,
            }
    return us_rows, stations


# --- Gazetteer ----------------------------------------------------------------


def _rank(name):
    """Lower is better: incorporated places, then other types, then CDP/CCD."""
    last = name.lower().rsplit(" ", 1)[-1]
    if last in ("cdp", "ccd"):
        return 2
    return 0 if last in INCORPORATED else 1


def load_gazetteer(path: str | Path) -> dict[tuple[str, str], tuple[float, float]]:
    """Return {(state, normalized_name): (lat, lng)}.

    On key collisions the best-ranked entry wins, then the larger ALAND. Names
    like "Athens-Clarke County unified government (balance)" also get an alias
    for the part before the hyphen/slash ("athens"), never overriding a real name.
    """
    with open(path, newline="", encoding="utf-8") as f:
        header = f.readline()
        delimiter = "|" if "|" in header else "\t"
        f.seek(0)
        reader = csv.reader(f, delimiter=delimiter)
        columns = {h.strip(): i for i, h in enumerate(next(reader))}
        best, aliases = {}, {}
        for row in reader:
            name = row[columns["NAME"]].strip()
            state = row[columns["USPS"]].strip()
            try:
                point = (float(row[columns["INTPTLAT"]]), float(row[columns["INTPTLONG"]]))
                aland = int(row[columns["ALAND"]])
            except ValueError:
                continue
            score = (_rank(name), -aland)
            key = (state, normalize_name(name))
            if key not in best or score < best[key][0]:
                best[key] = (score, point)
            if "(balance)" in name or "government" in name.lower():
                head = normalize_name(re.split(r"[-/]", name)[0], strip_type=False)
                alias = (state, head)
                if alias not in aliases or score < aliases[alias][0]:
                    aliases[alias] = (score, point)
    lookup = {k: v[1] for k, v in aliases.items()}
    lookup.update({k: v[1] for k, v in best.items()})  # real names win
    return lookup


# --- geocoding ----------------------------------------------------------------


def in_us(lat: float, lng: float) -> bool:
    """Coarse check that a coordinate is inside US bounds."""
    return LAT_RANGE[0] <= lat <= LAT_RANGE[1] and LNG_RANGE[0] <= lng <= LNG_RANGE[1]


def nominatim_geocoder(
    user_agent: str, timeout: float = 10, delay: float = 1.1
) -> Callable[[str, str], tuple[float, float] | None]:
    """Return a callable (city, state) -> (lat, lng) | None, 1 request/second."""
    import requests

    def geocode(city: str, state: str) -> tuple[float, float] | None:
        """One Nominatim lookup, rate limited by a sleep before each request."""
        time.sleep(delay)
        response = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={
                "city": city,
                "state": STATE_NAMES.get(state, state),
                "country": "USA",
                "format": "jsonv2",
                "limit": 1,
                "countrycodes": "us",
            },
            headers={"User-Agent": user_agent},
            timeout=timeout,
        )
        response.raise_for_status()
        hits = response.json()
        return (float(hits[0]["lat"]), float(hits[0]["lon"])) if hits else None

    return geocode


def load_cache(path: str | Path) -> dict[str, list[float] | None]:
    """Load the Nominatim result cache (empty if the file does not exist)."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save_cache(path: str | Path, cache: dict[str, list[float] | None]) -> None:
    """Write the Nominatim result cache as sorted JSON."""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=0, sort_keys=True)
        f.write("\n")


def resolve_locations(
    pairs: Iterable[tuple[str, str]],
    places: dict,
    cousubs: dict,
    cache: dict,
    geocoder: Callable[[str, str], tuple[float, float] | None] | None = None,
    max_calls: int = 400,
    on_cache_update: Callable[[dict], None] | None = None,
) -> tuple[dict[tuple[str, str], tuple[float, float, str]], dict[str, int]]:
    """Resolve unique (city, state) pairs.

    Order: places, cousubs, cached Nominatim result, live Nominatim (if a
    geocoder is given, up to ``max_calls``). Returns (resolved, stats) where
    resolved maps pair -> (lat, lng, source) and stats counts each outcome.
    """
    resolved = {}
    stats = {
        "place": 0,
        "cousub": 0,
        "nominatim_cache": 0,
        "nominatim_live": 0,
        "unresolved": 0,
        "live_calls": 0,
    }
    for city, state in sorted(pairs):
        result = None
        for source, table in (("place", places), ("cousub", cousubs)):
            for key in name_candidates(city):
                point = table.get((state, key))
                if point and in_us(*point):
                    result = (*point, source)
                    stats[source] += 1
                    break
            if result:
                break
        if result is None:
            cache_key = f"{city.lower()}|{state}"
            if cache_key in cache:
                point, origin = cache[cache_key], "nominatim_cache"
            elif geocoder and stats["live_calls"] < max_calls:
                stats["live_calls"] += 1
                try:
                    point = geocoder(city, state)
                except Exception:  # network trouble: don't cache, just skip
                    point = False
                if point is not False:
                    cache[cache_key] = list(point) if point else None
                    if on_cache_update:
                        on_cache_update(cache)
                origin = "nominatim_live"
            else:
                point, origin = None, None
            if point and in_us(*point):
                result = (point[0], point[1], "nominatim")
                stats[origin] += 1
        if result:
            resolved[(city, state)] = result
        else:
            stats["unresolved"] += 1
    return resolved, stats


# --- saving -------------------------------------------------------------------


def build_stations(
    stations: dict[int, dict[str, Any]], resolved: dict
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Merge coordinates into stations; return (rows, unresolved_rows)."""
    rows, unresolved = [], []
    for station in stations.values():
        hit = resolved.get((station["city"], station["state"]))
        if hit:
            rows.append(
                {**station, "latitude": hit[0], "longitude": hit[1], "geocode_source": hit[2]}
            )
        else:
            unresolved.append(station)
    return rows, unresolved


def write_unresolved(path: str | Path, unresolved: list[dict[str, Any]]) -> None:
    """Write stations that could not be geocoded, for manual review."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["opis_id", "name", "city", "state"])
        for s in sorted(unresolved, key=lambda s: s["opis_id"]):
            writer.writerow([s["opis_id"], s["name"], s["city"], s["state"]])


def save_stations(rows: list[dict[str, Any]], batch_size: int = 1000) -> int:
    """Upsert rows by opis_id, delete stations no longer present; return deleted count."""
    from django.db import transaction

    from routing.models import FuelStation

    fields = [
        "name",
        "address",
        "city",
        "state",
        "price",
        "latitude",
        "longitude",
        "geocode_source",
    ]
    objects = [FuelStation(**row) for row in rows]
    with transaction.atomic():
        for i in range(0, len(objects), batch_size):
            FuelStation.objects.bulk_create(
                objects[i : i + batch_size],
                update_conflicts=True,
                unique_fields=["opis_id"],
                update_fields=fields,
            )
        deleted, _ = FuelStation.objects.exclude(opis_id__in=[r["opis_id"] for r in rows]).delete()
    return deleted
