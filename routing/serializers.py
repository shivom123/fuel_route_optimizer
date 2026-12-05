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
