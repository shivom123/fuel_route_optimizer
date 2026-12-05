"""Tests for station cleaning, geocoding and the load_stations command."""

import csv
import tempfile
from decimal import Decimal
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings

from routing.models import FuelStation
from routing.services import station_loader as loader

CSV_HEADER = "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n"
GAZ_HEADER = (
    "USPS|GEOID|GEOIDFQ|ANSICODE|NAME|LSAD|FUNCSTAT|ALAND|AWATER|ALAND_SQMI|AWATER_SQMI"
    "|INTPTLAT|INTPTLONG\n"
)


def gaz_row(state, name, lat, lng, aland=1000):
    return f"{state}|0|0|0|{name}|00|A|{aland}|0|0|0|{lat}|{lng}\n"


class NormalizeNameTests(SimpleTestCase):
    def test_saint_louis_matches_gazetteer_form(self):
        self.assertEqual(loader.normalize_name("St. Louis"), "saint louis")
        self.assertEqual(loader.normalize_name("St. Louis city"), "saint louis")

    def test_fort_and_mount_abbreviations(self):
        self.assertEqual(
            loader.normalize_name("Ft Worth"), loader.normalize_name("Fort Worth city")
        )
        self.assertEqual(loader.normalize_name("Mt Vernon"), "mount vernon")

    def test_apostrophe_and_hyphen(self):
        self.assertEqual(loader.normalize_name("Coeur d'Alene"), "coeur dalene")
        self.assertEqual(loader.normalize_name("Wilkes-Barre"), "wilkes barre")

    def test_trailing_cdp_and_balance_suffixes(self):
        self.assertEqual(loader.normalize_name("Tomah CDP"), "tomah")
        self.assertEqual(
            loader.normalize_name("Louisville/Jefferson County metro government (balance)"),
            "louisville jefferson county",
        )

    def test_spaced_prefixes_and_diacritics(self):
        self.assertEqual(loader.normalize_name("Mc Kinney"), loader.normalize_name("McKinney"))
        self.assertEqual(loader.normalize_name("Cañon City"), loader.normalize_name("Canon City"))

    def test_candidates_keep_type_word_first(self):
        self.assertEqual(loader.name_candidates("Union City"), ["union city", "union"])
        self.assertEqual(loader.name_candidates("Tomah"), ["tomah"])


class CleaningTests(SimpleTestCase):
    def row(self, opis, city="Tomah", state="WI", price="3.00", name="A"):
        return {
            "OPIS Truckstop ID": str(opis),
            "Truckstop Name": name,
            "Address": "x",
            "City": city,
            "State": state,
            "Retail Price": price,
        }

    def test_canada_and_bad_prices_dropped(self):
        rows = [
            self.row(1, state="ON"),
            self.row(2, state="BC"),
            self.row(3, price="0"),
            self.row(4, price=""),
            self.row(5),
        ]
        us_rows, stations = loader.filter_and_dedupe(rows)
        self.assertEqual(us_rows, 1)
        self.assertEqual(list(stations), [5])

    def test_dedupe_keeps_lowest_price(self):
        rows = [
            self.row(7, price="3.50", name="HIGH"),
            self.row(7, price="3.10", name="LOW"),
            self.row(7, price="3.90", name="HIGHER"),
        ]
        _, stations = loader.filter_and_dedupe(rows)
        self.assertEqual(stations[7]["name"], "LOW")
        self.assertEqual(stations[7]["price"], Decimal("3.100"))


class GazetteerTests(SimpleTestCase):
    def test_city_preferred_over_cdp_then_larger_land(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gaz.txt"
            path.write_text(
                GAZ_HEADER
                + gaz_row("TX", "Springfield CDP", 1.0, -1.0, aland=9_000_000)
                + gaz_row("TX", "Springfield city", 30.0, -97.0, aland=10)
                + gaz_row("TX", "Dupe town", 31.0, -98.0, aland=5)
                + gaz_row("TX", "Dupe village", 32.0, -99.0, aland=50)
            )
            lookup = loader.load_gazetteer(path)
        self.assertEqual(lookup[("TX", "springfield")], (30.0, -97.0))
        self.assertEqual(lookup[("TX", "dupe")], (32.0, -99.0))

    def test_government_alias_never_overrides_real_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gaz.txt"
            path.write_text(
                GAZ_HEADER
                + gaz_row("GA", "Athens-Clarke County unified government (balance)", 33.9, -83.3)
                + gaz_row(
                    "GA", "Augusta-Richmond County consolidated government (balance)", 33.4, -82.0
                )
                + gaz_row("GA", "Augusta city", 10.0, -10.0)
            )
            lookup = loader.load_gazetteer(path)
        self.assertEqual(lookup[("GA", "athens")], (33.9, -83.3))
        self.assertEqual(lookup[("GA", "augusta")], (10.0, -10.0))

    def test_header_whitespace_is_stripped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gaz.txt"
            path.write_text(
                GAZ_HEADER.replace("INTPTLONG", "INTPTLONG   ")
                + gaz_row("WI", "Tomah city", 43.9, -90.5)
            )
            self.assertIn(("WI", "tomah"), loader.load_gazetteer(path))


class LoadStationsCommandTests(TestCase):
    def run_command(self, tmp, csv_text, *args):
        tmp = Path(tmp)
        (tmp / "prices.csv").write_text(csv_text)
        (tmp / "places.txt").write_text(
            GAZ_HEADER
            + gaz_row("WI", "Tomah city", 43.98, -90.5)
            + gaz_row("TX", "Fort Worth city", 32.75, -97.33)
        )
        (tmp / "cousubs.txt").write_text(GAZ_HEADER + gaz_row("OK", "Pryor Creek CCD", 36.3, -95.3))
        with override_settings(
            GAZETTEER_FILE=tmp / "places.txt",
            GAZETTEER_COUSUB_FILE=tmp / "cousubs.txt",
            GEOCODE_CACHE_FILE=tmp / "cache.json",
            UNRESOLVED_STATIONS_CSV=tmp / "unresolved.csv",
        ):
            out = StringIO()
            call_command(
                "load_stations",
                "--csv",
                str(tmp / "prices.csv"),
                "--no-nominatim",
                *args,
                stdout=out,
            )
        return out.getvalue()

    CSV = (
        CSV_HEADER
        + '1,TOMAH STOP,"I-94, EXIT 143",Tomah,WI,1,3.50\n'
        + '1,TOMAH STOP CHEAP,"I-94, EXIT 143",Tomah,WI,1,3.10\n'
        + "2,FW STOP,US-1,Ft Worth,TX,1,2.99\n"
        + "3,PRYOR,US-2,Pryor Creek,OK,1,3.20\n"
        + "4,CANADIAN,HWY,Toronto,ON,1,1.00\n"
        + "5,NOWHERE,US-3,Atlantis,TX,1,3.00\n"
    )

    def test_end_to_end_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = self.run_command(tmp, self.CSV)
            with open(Path(tmp) / "unresolved.csv", newline="") as f:
                unresolved = list(csv.DictReader(f))
        self.assertEqual(FuelStation.objects.count(), 3)
        self.assertEqual(FuelStation.objects.get(opis_id=1).name, "TOMAH STOP CHEAP")
        self.assertEqual(FuelStation.objects.get(opis_id=2).geocode_source, "place")
        self.assertEqual(FuelStation.objects.get(opis_id=3).geocode_source, "cousub")
        self.assertEqual([u["opis_id"] for u in unresolved], ["5"])
        self.assertIn("Nominatim live calls:    0", output)

    def test_idempotent_and_removes_stale_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_command(tmp, self.CSV)
            self.run_command(tmp, self.CSV)
            self.assertEqual(FuelStation.objects.count(), 3)
            self.run_command(tmp, self.CSV.replace("3,PRYOR,US-2,Pryor Creek,OK,1,3.20\n", ""))
        self.assertEqual(FuelStation.objects.count(), 2)

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_command(tmp, self.CSV, "--dry-run")
        self.assertEqual(FuelStation.objects.count(), 0)
