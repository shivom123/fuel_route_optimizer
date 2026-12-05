"""DRF exception handler: one JSON error format for every API failure."""

import logging
from typing import Any

from rest_framework import exceptions
from rest_framework.response import Response
from rest_framework.views import exception_handler

from .services.route_planner import PlannerError

logger = logging.getLogger(__name__)


def custom_exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    """Map domain and validation errors to {"error": code, "detail": ...} responses."""
    if isinstance(exc, PlannerError):
        data = getattr(context.get("request"), "data", None)
        start, finish = (
            (data.get("start"), data.get("finish")) if hasattr(data, "get") else (None, None)
        )
        logger.info("route start=%r finish=%r error=%s", start, finish, exc.code)
        return Response({"error": exc.code, "detail": str(exc)}, status=exc.http_status)
    if isinstance(exc, exceptions.ValidationError):
        return Response({"error": "invalid_request", "detail": exc.detail}, status=400)
    if isinstance(exc, exceptions.Throttled):
        headers = {"Retry-After": str(int(exc.wait))} if exc.wait else None
        return Response(
            {"error": "throttled", "detail": str(exc.detail)}, status=429, headers=headers
        )
    return exception_handler(exc, context)
