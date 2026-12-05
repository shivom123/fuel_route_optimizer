"""URL routes for the API and the map page."""

from django.urls import path
from django.views.generic import RedirectView
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from . import views

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="route-map"), name="home"),
    path("api/route/", views.RoutePlanView.as_view(), name="route-plan"),
    path("api/health/", views.HealthView.as_view(), name="health"),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
    path("map/", views.RouteMapView.as_view(), name="route-map"),
]
