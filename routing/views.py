"""Thin HTTP layer: validate input, call the route planner, shape responses."""

import logging
from urllib.parse import urlencode

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.views import View
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import RouteRequestSerializer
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


def _map_url(request, params: dict) -> str:
    query = urlencode(
        {
            "start": params["start"],
            "finish": params["finish"],
            "corridor_miles": params["corridor_miles"],
        }
    )
    return request.build_absolute_uri(reverse("route-map")) + "?" + query


class RoutePlanView(APIView):
    def post(self, request) -> Response:
        serializer = RouteRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({"error": "invalid_request", "detail": serializer.errors}, status=400)
        params = serializer.validated_data
        try:
            result = _run_planner(params)
        except PlannerError as exc:
            logger.info(
                "route start=%r finish=%r error=%s", params["start"], params["finish"], exc.code
            )
            return Response({"error": exc.code, "detail": str(exc)}, status=exc.http_status)
        return Response({**result, "map_url": _map_url(request, params)})


class RouteMapView(View):
    template_name = "routing/map.html"

    def get(self, request) -> HttpResponse:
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
    def get(self, request) -> Response:
        key = (settings.ORS_API_KEY or "").strip()
        return Response(
            {
                "status": "ok",
                "stations_loaded": len(get_station_index()),
                "ors_configured": bool(key) and key != PLACEHOLDER_KEY,
            }
        )
