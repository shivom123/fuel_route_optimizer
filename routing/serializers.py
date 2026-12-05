"""Request validation for the route API."""

from django.conf import settings
from rest_framework import serializers


class RouteRequestSerializer(serializers.Serializer):
    start = serializers.CharField(max_length=200, trim_whitespace=True)
    finish = serializers.CharField(max_length=200, trim_whitespace=True)
    corridor_miles = serializers.FloatField(
        required=False,
        min_value=1,
        max_value=settings.MAX_CORRIDOR_MILES,
        default=settings.DEFAULT_CORRIDOR_MILES,
    )


# --- Response serializers: used only to document the API (OpenAPI), never to render it ---


class LocationSerializer(serializers.Serializer):
    query = serializers.CharField(help_text="The text or coordinates you sent.")
    label = serializers.CharField(help_text="Resolved place name, or the coordinates.")
    lat = serializers.FloatField()
    lng = serializers.FloatField()


class VehicleSerializer(serializers.Serializer):
    range_miles = serializers.FloatField()
    mpg = serializers.FloatField()
    starts_with_full_tank = serializers.BooleanField()


class FuelStopSerializer(serializers.Serializer):
    order = serializers.IntegerField(help_text="1-based position along the route.")
    opis_id = serializers.IntegerField()
    name = serializers.CharField()
    address = serializers.CharField()
    city = serializers.CharField()
    state = serializers.CharField()
    lat = serializers.FloatField(help_text="City-level station coordinates.")
    lng = serializers.FloatField()
    mile_marker = serializers.FloatField(help_text="Road miles from the start.")
    off_route_miles = serializers.FloatField(help_text="Straight-line distance from the route.")
    price_per_gallon = serializers.FloatField(help_text="USD per gallon, 3 decimals.")
    gallons = serializers.FloatField(help_text="Gallons bought at this stop.")
    cost = serializers.FloatField(help_text="USD for this stop, rounded to cents.")
    fuel_on_arrival_miles = serializers.FloatField(
        help_text="Range left on arrival, before buying."
    )


class MetaSerializer(serializers.Serializer):
    external_api_calls = serializers.IntegerField(help_text="Calls made to OpenRouteService.")
    cached = serializers.BooleanField(help_text="True when the whole plan came from the cache.")
    elapsed_ms = serializers.FloatField()
    corridor_miles_used = serializers.FloatField()
    stations_in_corridor = serializers.IntegerField()
    route_points_returned = serializers.IntegerField()


class RoutePlanResponseSerializer(serializers.Serializer):
    start = LocationSerializer()
    finish = LocationSerializer()
    total_distance_miles = serializers.FloatField()
    estimated_duration_hours = serializers.FloatField()
    total_gallons_purchased = serializers.FloatField(help_text="The starting tank is free.")
    total_fuel_cost = serializers.FloatField(help_text="Sum of the stop costs, USD.")
    currency = serializers.CharField()
    vehicle = VehicleSerializer()
    fuel_stops = FuelStopSerializer(many=True)
    note = serializers.CharField(allow_null=True, help_text="Set when no fuel stop is needed.")
    route = serializers.JSONField(
        help_text="GeoJSON FeatureCollection with [lng, lat] coordinates: one LineString "
        "(kind=route) plus Point features for start, finish and each fuel_stop."
    )
    meta = MetaSerializer()
    map_url = serializers.URLField(help_text="Map page for the same request.")


class ErrorResponseSerializer(serializers.Serializer):
    error = serializers.CharField(help_text="Machine-readable error code.")
    detail = serializers.JSONField(help_text="Message, or field errors for invalid_request.")


class HealthResponseSerializer(serializers.Serializer):
    status = serializers.CharField()
    stations_loaded = serializers.IntegerField()
    ors_configured = serializers.BooleanField()
