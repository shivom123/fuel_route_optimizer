"""Database models: the cleaned, geocoded fuel stations."""

from django.db import models


class FuelStation(models.Model):
    """One row per unique OPIS station, at its lowest listed price.

    Coordinates are city-level (centroid of the Census place), not the
    street address.
    """

    GEOCODE_SOURCES = [
        ("place", "Census place"),
        ("cousub", "Census county subdivision"),
        ("nominatim", "Nominatim"),
    ]

    opis_id = models.PositiveIntegerField(unique=True)  # "OPIS Truckstop ID"
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=2, db_index=True)
    price = models.DecimalField(max_digits=6, decimal_places=3)  # USD per gallon
    latitude = models.FloatField()
    longitude = models.FloatField()
    geocode_source = models.CharField(max_length=20, choices=GEOCODE_SOURCES)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["state", "city", "name"]
        indexes = [models.Index(fields=["state", "city"])]

    def __str__(self):
        return f"{self.name} ({self.city}, {self.state}) ${self.price}"
