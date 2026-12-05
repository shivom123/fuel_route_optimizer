"""Tests for the FuelStation model constraints and queryset helpers."""

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.test import TestCase

from routing.models import FuelStation


def row(opis_id: int, **overrides) -> dict:
    data = {
        "opis_id": opis_id,
        "name": f"Station {opis_id}",
        "address": "1 Main St",
        "city": "Tomah",
        "state": "WI",
        "price": Decimal("3.100"),
        "latitude": 43.98,
        "longitude": -90.5,
        "geocode_source": FuelStation.GeocodeSource.PLACE,
    }
    return {**data, **overrides}


class ConstraintTests(TestCase):
    def assert_rejected(self, **overrides):
        with self.assertRaises(IntegrityError), transaction.atomic():
            FuelStation.objects.create(**row(1, **overrides))
        self.assertEqual(FuelStation.objects.count(), 0)

    def test_price_must_be_positive(self):
        self.assert_rejected(price=Decimal("0"))
        self.assert_rejected(price=Decimal("-1.5"))

    def test_latitude_and_longitude_must_be_in_range(self):
        self.assert_rejected(latitude=90.5)
        self.assert_rejected(longitude=-181)

    def test_valid_row_is_accepted(self):
        FuelStation.objects.create(**row(1))
        self.assertEqual(FuelStation.objects.count(), 1)

    def test_geocode_source_choices(self):
        self.assertEqual(FuelStation.GeocodeSource.COUSUB.label, "Census county subdivision")
        self.assertEqual(
            FuelStation.GeocodeSource("nominatim"), FuelStation.GeocodeSource.NOMINATIM
        )


class QuerySetTests(TestCase):
    def test_upsert_many_is_idempotent(self):
        rows = [row(1), row(2), row(3)]
        self.assertEqual(FuelStation.objects.upsert_many(rows), 0)
        self.assertEqual(FuelStation.objects.upsert_many(rows), 0)
        self.assertEqual(FuelStation.objects.count(), 3)

    def test_upsert_many_updates_and_deletes_stale_rows(self):
        FuelStation.objects.upsert_many([row(1), row(2), row(3)])
        deleted = FuelStation.objects.upsert_many(
            [row(1, price=Decimal("2.500"), name="Renamed"), row(2)], batch_size=1
        )
        self.assertEqual(deleted, 1)
        self.assertEqual(sorted(FuelStation.objects.values_list("opis_id", flat=True)), [1, 2])
        updated = FuelStation.objects.get(opis_id=1)
        self.assertEqual((updated.name, updated.price), ("Renamed", Decimal("2.500")))

    def test_upsert_many_ignores_filters_on_the_queryset(self):
        FuelStation.objects.upsert_many([row(1), row(2, state="TX")])
        FuelStation.objects.filter(state="WI").upsert_many([row(1), row(2, state="TX")])
        self.assertEqual(FuelStation.objects.count(), 2)

    def test_index_rows_shape(self):
        FuelStation.objects.upsert_many([row(7)])
        [record] = FuelStation.objects.index_rows()
        self.assertEqual(record[:5], (7, "Station 7", "1 Main St", "Tomah", "WI"))
        self.assertEqual(record[5:], (43.98, -90.5, Decimal("3.100")))
