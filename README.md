# Fuel Route Optimizer

[![CI](https://github.com/shivom123/fuel_route_optimizer/actions/workflows/ci.yml/badge.svg)](https://github.com/shivom123/fuel_route_optimizer/actions/workflows/ci.yml)

A Django REST API that takes a start and a finish inside the USA and returns the driving route, the
cheapest places to buy fuel along it, and the total fuel cost. The vehicle has a 500 mile range, does
10 miles per gallon and starts with a full tank. Fuel prices come from the provided CSV. A built-in
Leaflet page draws the route and the stops on a map.

![Route map: Chicago to Dallas](docs/map-screenshot.png)

## Features

- Driving route as GeoJSON, plus a map page at `/map/` (Leaflet + OpenStreetMap).
- Cheapest fuel stops along the route, chosen by an optimizer that is checked against a brute-force solver.
- Total fuel cost and gallons bought, with a stop-by-stop breakdown.
- 1 to 3 external API calls per request (1 for coordinates, up to 3 for place names, 0 when cached).
- Plan and geocode caching, so repeated requests are answered in a few milliseconds.
- Interactive API docs (Swagger UI at `/api/docs/`, OpenAPI schema at `/api/schema/`).
- Per-IP rate limiting on the API (default 30 requests a minute).
- Postman collection with automated checks, runnable with newman, and GitHub Actions CI.

## Tech stack

Python 3.12+, Django 6.1.3, Django REST Framework, OpenRouteService (routing and geocoding),
numpy and scipy (KD-tree corridor search), drf-spectacular (OpenAPI), Leaflet + OpenStreetMap tiles,
SQLite, GitHub Actions.

## Quick start

Requires Python 3.12 or newer and git.

```bash
git clone https://github.com/shivom123/fuel_route_optimizer.git
cd fuel_route_optimizer
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # then edit .env: set ORS_API_KEY and DJANGO_SECRET_KEY
python manage.py migrate
python manage.py load_stations
python manage.py runserver
```

Open http://127.0.0.1:8000/map/ and plan a route.

- Generate a secret key with
  `python -c "from django.core.management.utils import get_random_secret_key as g; print(g())"`.
- Get a free OpenRouteService key at https://account.heigit.org and put it in `.env` as `ORS_API_KEY`.
- `load_stations` reads `data/geocode_cache.json`, which is committed, so it makes no Nominatim
  (geocoding) calls and takes a couple of seconds. It should report 6619 stations saved.
- Check the setup with `curl http://127.0.0.1:8000/api/health/`. It should show
  `"stations_loaded": 6619` and `"ors_configured": true`.

Settings can be overridden in `.env`: `DEFAULT_CORRIDOR_MILES`, `MAX_CORRIDOR_MILES`,
`VEHICLE_RANGE_MILES`, `VEHICLE_MPG`, `ROUTE_CACHE_SECONDS`, `GEOCODE_CACHE_SECONDS`,
`API_THROTTLE_RATE` (per-IP limit for `/api/`, default `30/min`) and `REDIS_URL` (optional shared cache). Keep `DJANGO_SECRET_KEY` private and set `DJANGO_DEBUG=False` outside local use.

## API reference

Interactive docs: http://127.0.0.1:8000/api/docs/ (Swagger UI) and http://127.0.0.1:8000/api/schema/ (OpenAPI).
The `/api/` endpoints are limited per IP address (`API_THROTTLE_RATE`); `/api/health/` is not.

### `POST /api/route/`

| Field | Type | Required | Notes |
|---|---|---|---|
| `start` | string | yes | Place name (`"Chicago, IL"`) or coordinates (`"41.8781,-87.6298"`), max 200 chars. |
| `finish` | string | yes | Same format as `start`. |
| `corridor_miles` | number | no | Search width either side of the route, 1 to 25. Default 10. |

```bash
curl -X POST http://127.0.0.1:8000/api/route/ \
  -H "Content-Type: application/json" \
  -d '{"start": "Chicago, IL", "finish": "Dallas, TX"}'
```

Real response for the request above, shortened where marked (3 of 4 stops and most of `route` omitted):

```jsonc
{
  "start":  {"query": "Chicago, IL", "label": "Chicago, IL, USA", "lat": 41.87897, "lng": -87.66063},
  "finish": {"query": "Dallas, TX",  "label": "Dallas, TX, USA",  "lat": 32.73621, "lng": -96.78436},
  "total_distance_miles": 971.0,
  "estimated_duration_hours": 15.34,
  "total_gallons_purchased": 47.1,
  "total_fuel_cost": 135.95,
  "currency": "USD",
  "vehicle": {"range_miles": 500.0, "mpg": 10.0, "starts_with_full_tank": true},
  "fuel_stops": [
    {
      "order": 1, "opis_id": 69861, "name": "HUCKS FOOD & FUEL #379", "address": "I-57, EXIT 53",
      "city": "Marion", "state": "IL", "lat": 37.73445, "lng": -88.94116,
      "mile_marker": 318.1, "off_route_miles": 1.0, "price_per_gallon": 2.929,
      "gallons": 29.36, "cost": 85.99, "fuel_on_arrival_miles": 181.9
    }
    // ... 3 more stops: Texarkana TX (mile 793.6), Hooks TX (805.5), Caddo Mills TX (926.8)
  ],
  "note": null,
  "route": {
    "type": "FeatureCollection",
    "features": [
      {"type": "Feature", "properties": {"kind": "route"},
       "geometry": {"type": "LineString",
                    "coordinates": [[-87.66063, 41.87899], [-87.6556, 41.87553], [-87.64469, 41.86609]]}}
      // ... 712 more points, then Point features for start, finish and each fuel stop
    ]
  },
  "meta": {"corridor_miles_used": 10.0, "stations_in_corridor": 190, "route_points_returned": 715,
           "external_api_calls": 3, "cached": false, "elapsed_ms": 1360.1},
  "map_url": "http://127.0.0.1:8000/map/?start=Chicago%2C+IL&finish=Dallas%2C+TX&corridor_miles=10.0"
}
```

| Field | Meaning |
|---|---|
| `total_distance_miles`, `estimated_duration_hours` | Road distance and driving time from OpenRouteService. |
| `total_gallons_purchased`, `total_fuel_cost` | Fuel bought at stops (the starting tank is free). The cost is in USD and equals the sum of the stop costs. |
| `fuel_stops[].mile_marker` | Road miles from the start. |
| `fuel_stops[].off_route_miles` | Straight-line distance from the route to the station's coordinates. |
| `fuel_stops[].fuel_on_arrival_miles` | Range left when arriving, before buying. |
| `route` | GeoJSON FeatureCollection (coordinates are `[lng, lat]`): the route line plus start, finish and stop points. |
| `note` | Set when no stop is needed (route within range). |
| `meta` | External API calls made, whether the answer was cached, timing, corridor used. |
| `map_url` | Link to the map page for the same request. |

Errors return `{"error": "<code>", "detail": "<message>"}`:

| HTTP | `error` | When |
|---|---|---|
| 400 | `invalid_request` | Missing or invalid fields (for example `corridor_miles` above 25). |
| 400 | `invalid_location` | Coordinates out of range, or start and finish are the same place. |
| 400 | `location_outside_usa` | Location is outside the US (including Canadian province codes such as `ON`). |
| 400 | `location_not_found` | The geocoder found nothing for a place name. |
| 422 | `route_not_possible` | OpenRouteService could not build a driving route. |
| 422 | `no_fuel_coverage` | A gap longer than the vehicle range with no station, even with the widest corridor. |
| 429 | `routing_quota_exceeded` | OpenRouteService quota or rate limit hit. |
| 429 | `throttled` | Too many requests from your IP (see `API_THROTTLE_RATE`); check the `Retry-After` header. |
| 500 | `routing_not_configured` | `ORS_API_KEY` missing or rejected. |
| 502 | `routing_unavailable` | OpenRouteService timeout, outage or bad response. |
| 503 | `stations_not_loaded` | No stations in the database. Run `load_stations`. |

### `GET /map/`

Interactive map page. Without parameters it shows a form. With `?start=...&finish=...&corridor_miles=...`
it plans the route and draws it: route line, start and finish markers, numbered fuel stops with popups,
and a summary table. It uses the same planner and cache as the API.

### `GET /api/health/`

Returns `{"status": "ok", "stations_loaded": 6619, "ors_configured": true}`. It never exposes the key.

## How it works

### Data preparation (`python manage.py load_stations`)

1. Read the CSV, trim whitespace, and drop Canadian provinces and rows without a positive price.
   8,151 rows become 7,531 US rows.
2. Keep one row per OPIS station ID, the one with the lowest price: 6,626 unique stations.
3. Give each unique (city, state) pair coordinates, in this order:
   US Census Gazetteer places, then Census county subdivisions, then Nominatim (OpenStreetMap)
   for the leftovers. City names are normalised first (case, punctuation, "St"/"Saint", "Mc Kinney",
   accents and type words such as "city" or "CDP").
4. Nominatim answers (including misses) are cached in `data/geocode_cache.json`, capped at 400
   requests per run and limited to one request per second.
5. Save to SQLite. The command is idempotent and removes stations that left the CSV.

Result: 6,619 of 6,626 stations (99.89%) got coordinates: 6,301 from Census places, 128 from county
subdivisions and 190 from Nominatim. 7 stations stayed unresolved and are listed in
`data/unresolved_stations.csv`.

### Request flow

1. Validate the body. Use coordinates directly or geocode the place name (cached for 7 days).
   Check both points are in the US.
2. One OpenRouteService directions call returns the route as an encoded polyline, with distance and time.
3. Compute running mileage along the polyline and scale it so the total equals ORS's road distance.
4. Sample the route about every mile and find stations within the corridor using a KD-tree on unit
   sphere vectors. The station index (6,619 rows) lives in memory and loads once.
5. Run the greedy optimizer. If a gap with no station appears, retry once with the 25 mile corridor.
6. Build the response, cache it for 24 hours and return it.

### Optimizer

Fuel is tracked in miles of range, and the start is a free full tank. At each stop:

1. If the finish is within the current range, stop.
2. If a cheaper station is within range, buy just enough to reach the nearest one.
3. Else if the finish is within one tank, buy just enough to finish.
4. Else fill the tank and drive to the cheapest station in range (farthest on ties).
5. If nothing is in range, report `no_fuel_coverage`.

A test compares this greedy plan with a brute-force dynamic programming solver on 300 seeded random
instances (feasible and infeasible) and requires identical costs.

### External API call budget

| Input | Geocode | Directions | Total |
|---|---|---|---|
| Both as coordinates | 0 | 1 | **1** |
| One place name, one coordinate pair | 1 | 1 | 2 |
| Two place names | 2 | 1 | **3** |
| Place name already geocoded earlier | 0 | 1 | 1 to 2 |
| Same request repeated (plan cached) | 0 | 0 | **0** |

### Design notes

- **Custom exception handler** (`routing/exceptions.py`): domain errors (`PlannerError`) stay plain Python
  exceptions with a code and HTTP status. One DRF handler turns them, validation errors and throttling
  into the same `{"error": ..., "detail": ...}` JSON, so the view only describes the happy path.
- **Throttling**: DRF's `AnonRateThrottle` limits each IP on `/api/route/`, which protects the
  OpenRouteService quota. The health check is exempt. The counters use the Django cache, so with several
  workers set `REDIS_URL`.
- **Model constraints and manager**: `FuelStation` has database `CheckConstraint`s (positive price,
  valid coordinates), `TextChoices` for the geocode source, and a queryset with `index_rows()` and
  `upsert_many()`. The loader stays free of Django imports and the command saves through the manager.
- **Protocol-based dependencies**: the planner depends on small `RoutingProvider` and `StationFinder`
  protocols (`routing/services/interfaces.py`), not concrete classes, so tests inject fakes without patching.
- **Money**: the optimizer works in floats; the response builder computes each stop cost in `Decimal`,
  rounds half up to cents and sums those, so the total always equals the stop costs exactly.

## Assumptions

| Assumption | Value |
|---|---|
| Starting fuel | Full tank, free; nothing is bought at the start |
| Range and efficiency | 500 miles, 10 miles per gallon |
| Arrival | The plan aims to arrive with an empty tank; no extra fuel is bought |
| Corridor | Stations within 10 miles of the route, widened to 25 miles only if needed |
| Price | Lowest listed price per OPIS station |
| Coverage | US stations only (Canadian rows are dropped) |
| Station location | City level: the Census centroid of the station's city, not the exact address |
| Detours | Ignored: a stop is treated as being on the route |

## Performance

Measured on a laptop (WSL2) against the live OpenRouteService API, fresh server, station index loaded:

| Request | External calls | Server time | Client time | Response |
|---|---|---|---|---|
| Chicago to Dallas, place names, uncached | 3 | 1360 ms | 1367 ms | 17.4 KB |
| Same request again (cached) | 0 | 1.5 ms | 6 ms | 17.4 KB |
| Chicago to Dallas, coordinates | 1 | 290 ms | 302 ms | 17.3 KB |
| New York to Los Angeles, uncached | 3 | 1055 ms | 1066 ms | 54.6 KB |
| New York to Los Angeles, cached | 0 | 3.6 ms | 9 ms | 54.6 KB |

Time is dominated by OpenRouteService (each call took roughly 250 to 650 ms, and occasionally several
seconds). Our own work (corridor search, optimizer, response) was about 30 ms for Chicago to Dallas and
70 ms for New York to Los Angeles. The station index loads from SQLite in about 90 ms once per process.

## Testing

```bash
python manage.py test routing        # 91 tests, no network needed
pip install -r requirements-dev.txt  # adds ruff
ruff check . && ruff format --check .
```

Postman: import both files from `postman/` (collection and the "Local" environment), pick the environment
and run the collection in order. Or from the command line, with the server running:

```bash
npx --yes newman run postman/Fuel_Route_Optimizer.postman_collection.json \
    -e postman/Fuel_Route_Optimizer.local.postman_environment.json
```

It sends 13 requests with 80 assertions (cost and gallon totals add up, no leg longer than 500 miles,
caching, error codes, map page).

## Project structure

```
config/                  Django settings (env based), URLs
.github/workflows/ci.yml  Lint, format, check and tests on Python 3.12 and 3.13
routing/
  models.py              FuelStation, constraints, queryset helpers
  exceptions.py          DRF exception handler (one error format)
  constants.py           State names, Canadian province codes
  views.py serializers.py urls.py   Thin HTTP layer
  services/
    route_planner.py     Orchestration, caching, error mapping
    ors_client.py        OpenRouteService client (no retries, key only in a header)
    station_index.py     In-memory stations + KD-tree corridor search
    optimizer.py         Greedy fuel planner (pure Python)
    geo.py               Haversine, mileage, sampling, coordinate parsing
    interfaces.py        Protocols for the routing provider and station finder
    station_loader.py    CSV cleaning, dedupe, geocoding
  management/commands/load_stations.py
  templates/routing/map.html   Leaflet map page
  tests/                 90 unit and API tests
data/                    Fuel CSV, Census Gazetteer files, geocode cache
postman/                 Collection and local environment
```

## Limitations and next steps

- Station coordinates are city centroids, so a truck stop can be a few miles from where it is drawn.
  Geocoding exact addresses would improve accuracy and the "within 10 miles" test.
- Detours are ignored. A real planner would add the extra distance to reach each exit to the cost.
- The optimizer minimises fuel cost only, so long routes can include small top-up stops (1-2 gallons)
  that save cents. A real product would add a per-stop cost (time, detour) or a minimum purchase; that
  is a product decision, so I kept the pure cost-optimal version, verified against a brute-force solver.
- The default cache is per process. Behind several workers set `REDIS_URL` (supported) so they share it.
- SQLite plus an in-memory index is fine for about 7,000 stations. For nationwide scale or live
  queries, PostGIS would be the next step.
- Prices are a static CSV snapshot. Real-time prices would need a feed and cache invalidation.
- The API has per-IP rate limiting but no authentication, and `/map/` (which also calls the planner) is
  not throttled. OpenRouteService is called synchronously, so an async view or a task queue would
  help under load.
- `is_in_usa` uses rough bounding boxes, so some points near the border can be misclassified.
- Map tiles come from OpenStreetMap's volunteer servers, which require a Referer header; the tile
  layer sets `referrerPolicy` because Django's default Referrer-Policy (`same-origin`) would strip it.
  For production I'd use a commercial or self-hosted tile provider.
