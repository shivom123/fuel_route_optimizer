"""Database models: the cleaned, geocoded fuel stations."""

from typing import Any

from django.db import models, transaction


class FuelStationQuerySet(models.QuerySet):
    """Bulk helpers used by the station index and the load_stations command."""

    def index_rows(self) -> models.QuerySet:
        """Rows for the in-memory StationIndex, in one query."""
        return self.values_list(
            "opis_id", "name", "address", "city", "state", "latitude", "longitude", "price"
        )

    def upsert_many(self, rows: list[dict[str, Any]], batch_size: int = 1000) -> int:
        """Insert or update stations by opis_id and delete any not in rows.

        Returns the number of stale stations deleted. Safe to run repeatedly.
        """
        manager = self.model._default_manager  # ignore any filter on this queryset
        update_fields = [
            f.name
            for f in self.model._meta.concrete_fields
            if f.name not in ("id", "opis_id", "updated_at")
        ]
        objects = [self.model(**row) for row in rows]
        with transaction.atomic():
            for i in range(0, len(objects), batch_size):
                manager.bulk_create(
                    objects[i : i + batch_size],
                    update_conflicts=True,
                    unique_fields=["opis_id"],
                    update_fields=update_fields,
                )
            deleted, _ = manager.exclude(opis_id__in=[r["opis_id"] for r in rows]).delete()
        return deleted


class FuelStation(models.Model):
    """One row per unique OPIS station, at its lowest listed price.

    Coordinates are city-level (centroid of the Census place), not the
    street address.
    """

    class GeocodeSource(models.TextChoices):
        PLACE = "place", "Census place"
        COUSUB = "cousub", "Census county subdivision"
        NOMINATIM = "nominatim", "Nominatim"

    opis_id = models.PositiveIntegerField(unique=True)  # "OPIS Truckstop ID"
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=2, db_index=True)
    price = models.DecimalField(max_digits=6, decimal_places=3)  # USD per gallon
    latitude = models.FloatField()
    longitude = models.FloatField()
    geocode_source = models.CharField(max_length=20, choices=GeocodeSource)
    updated_at = models.DateTimeField(auto_now=True)

    objects = FuelStationQuerySet.as_manager()

    class Meta:
        ordering = ["state", "city", "name"]
        indexes = [models.Index(fields=["state", "city"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(price__gt=0), name="fuelstation_price_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(latitude__gte=-90, latitude__lte=90),
                name="fuelstation_latitude_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(longitude__gte=-180, longitude__lte=180),
                name="fuelstation_longitude_valid",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.city}, {self.state}) ${self.price}"
