"""Thin HTTP layer: validate input, call the route planner, shape responses."""

import logging
from urllib.parse import urlencode

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.views import View
from drf_spectacular.utils import OpenApiExample, extend_schema
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import (
    ErrorResponseSerializer,
    HealthResponseSerializer,
    RoutePlanResponseSerializer,
    RouteRequestSerializer,
)
from .services.ors_client import PLACEHOLDER_KEY
from .services.route_planner import PlannerError, get_route_planner
from .services.station_index import get_station_index

logger = logging.getLogger(__name__)


def _run_planner(params: dict) -> dict:
    """Plan a route and log one line about it."""
    result = get_route_planner().plan(params["start"], params["finish"], params["corridor_miles"])
    meta = result["meta"]
    logger.info(
        "route start=%r finish=%r calls=%s cached=%s elapsed_ms=%s",
        params["start"],
        params["finish"],
        meta["external_api_calls"],
        meta["cached"],
        meta["elapsed_ms"],
    )
    return result


def _map_url(request: HttpRequest, params: dict) -> str:
    query = urlencode(
        {
            "start": params["start"],
            "finish": params["finish"],
            "corridor_miles": params["corridor_miles"],
        }
    )
    return request.build_absolute_uri(reverse("route-map")) + "?" + query


ROUTE_PLAN_DOCS = extend_schema(
    summary="Plan a route with the cheapest fuel stops",
    description=(
        "Resolves start and finish (place names or `lat,lng`), makes one directions call and "
        "returns the route, optimal fuel stops and total cost. Place names cost one extra "
        "geocoding call each; identical requests are served from cache."
    ),
    request=RouteRequestSerializer,
    responses={
        200: RoutePlanResponseSerializer,
        400: ErrorResponseSerializer,
        422: ErrorResponseSerializer,
        429: ErrorResponseSerializer,
        500: ErrorResponseSerializer,
        502: ErrorResponseSerializer,
        503: ErrorResponseSerializer,
    },
    examples=[
        OpenApiExample(
            "Chicago to Dallas",
            value={"start": "Chicago, IL", "finish": "Dallas, TX"},
            request_only=True,
        ),
        OpenApiExample(
            "Coordinates with a wider corridor",
            value={"start": "41.8781,-87.6298", "finish": "32.7767,-96.7970", "corridor_miles": 20},
            request_only=True,
        ),
    ],
)


class RoutePlanView(APIView):
    @ROUTE_PLAN_DOCS
    def post(self, request: Request) -> Response:
        serializer = RouteRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)  # errors formatted by custom_exception_handler
        params = serializer.validated_data
        result = _run_planner(params)  # PlannerError is also handled there
        return Response({**result, "map_url": _map_url(request, params)})


class RouteMapView(View):
    template_name = "routing/map.html"

    def get(self, request: HttpRequest) -> HttpResponse:
        context = {
            "start": request.GET.get("start", ""),
            "finish": request.GET.get("finish", ""),
            "data": None,
            "error": None,
        }
        if "start" not in request.GET and "finish" not in request.GET:
            return render(request, self.template_name, context)
        serializer = RouteRequestSerializer(data=request.GET)
        if not serializer.is_valid():
            context["error"] = "; ".join(
                f"{field}: {' '.join(map(str, errors))}"
                for field, errors in serializer.errors.items()
            )
            return render(request, self.template_name, context, status=400)
        try:
            context["data"] = _run_planner(serializer.validated_data)
        except PlannerError as exc:
            context["error"] = str(exc)
            return render(request, self.template_name, context, status=exc.http_status)
        return render(request, self.template_name, context)


class HealthView(APIView):
    throttle_classes = []  # monitoring must never be rate limited

    @extend_schema(summary="Service health", responses=HealthResponseSerializer)
    def get(self, request: Request) -> Response:
        key = (settings.ORS_API_KEY or "").strip()
        return Response(
            {
                "status": "ok",
                "stations_loaded": len(get_station_index()),
                "ors_configured": bool(key) and key != PLACEHOLDER_KEY,
            }
        )
