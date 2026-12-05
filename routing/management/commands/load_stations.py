"""Management command: clean, dedupe, geocode and save fuel stations."""

import time

from django.conf import settings
from django.core.management.base import BaseCommand

from routing.models import FuelStation
from routing.services import station_loader as loader
from routing.services.station_index import clear_station_index_cache

USER_AGENT = "fuel-route-optimizer/1.0 (pythondevshiv@gmail.com)"
MAX_NOMINATIM_CALLS = 400  # hard cap per run, to stay polite to the free service
TARGET_MATCH_RATE = 98  # percent of stations that should get coordinates
UNRESOLVED_SHOWN = 20


class Command(BaseCommand):
    help = "Clean, dedupe and geocode the fuel price CSV into FuelStation rows."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--csv", default=str(settings.FUEL_PRICES_CSV), help="Fuel prices CSV path."
        )
        parser.add_argument(
            "--no-nominatim", action="store_true", help="Never call Nominatim (cache still used)."
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Do everything except write to the database."
        )

    def handle(self, *args, **options) -> None:
        started = time.time()
        rows = loader.read_csv(options["csv"])
        us_rows, stations = loader.filter_and_dedupe(rows)

        places = loader.load_gazetteer(settings.GAZETTEER_FILE)
        cousubs = loader.load_gazetteer(settings.GAZETTEER_COUSUB_FILE)

        cache_path = settings.GEOCODE_CACHE_FILE
        cache = loader.load_cache(cache_path)
        geocoder = None if options["no_nominatim"] else loader.nominatim_geocoder(USER_AGENT)
        pairs = {(s["city"], s["state"]) for s in stations.values()}
        resolved, stats = loader.resolve_locations(
            pairs,
            places,
            cousubs,
            cache,
            geocoder,
            max_calls=MAX_NOMINATIM_CALLS,
            on_cache_update=lambda c: loader.save_cache(cache_path, c),
        )

        good, unresolved = loader.build_stations(stations, resolved)
        loader.write_unresolved(settings.UNRESOLVED_STATIONS_CSV, unresolved)

        deleted = 0
        if not options["dry_run"]:
            deleted = FuelStation.objects.upsert_many(good)
            clear_station_index_cache()  # pick up the reload in this process

        by_source = {}
        for row in good:
            by_source[row["geocode_source"]] = by_source.get(row["geocode_source"], 0) + 1
        rate = 100 * len(good) / len(stations) if stations else 0

        out = self.stdout.write
        out(f"Raw CSV rows:            {len(rows)}")
        out(f"US rows (valid price):   {us_rows}")
        out(f"Unique stations:         {len(stations)}")
        out(f"Unique (city, state):    {len(pairs)}")
        out("Stations resolved by:")
        for source in ("place", "cousub", "nominatim"):
            out(f"  {source:<10} {by_source.get(source, 0)}")
        out(
            f"  (city/state pairs: place {stats['place']}, cousub {stats['cousub']}, "
            f"nominatim cache {stats['nominatim_cache']}, "
            f"nominatim live {stats['nominatim_live']}, "
            f"unresolved {stats['unresolved']})"
        )
        out(f"Unresolved stations:     {len(unresolved)}")
        style = self.style.SUCCESS if rate >= TARGET_MATCH_RATE else self.style.WARNING
        out(style(f"Match rate:              {rate:.2f}% (target >= {TARGET_MATCH_RATE}%)"))
        out(f"Nominatim live calls:    {stats['live_calls']}")
        if options["dry_run"]:
            out(self.style.WARNING("Dry run: database not written."))
        else:
            out(f"Saved {len(good)} stations, deleted {deleted} stale.")
        out(f"Runtime:                 {time.time() - started:.1f}s")
        if unresolved:
            shown = min(UNRESOLVED_SHOWN, len(unresolved))
            out(f"First {shown} unresolved (full list: {settings.UNRESOLVED_STATIONS_CSV}):")
            for s in sorted(unresolved, key=lambda s: s["opis_id"])[:UNRESOLVED_SHOWN]:
                out(f"  {s['opis_id']}  {s['name']}  {s['city']}, {s['state']}")
