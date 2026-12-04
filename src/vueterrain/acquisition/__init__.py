"""Acquisition des données (IGN Géoplateforme, Copernicus, Panoramax) : voir docs/PLAN.md."""

from vueterrain.acquisition.cache import DiskCache
from vueterrain.acquisition.geoplateforme import (
    GeoplateformeElevationProvider,
    GeoplateformeOrthoProvider,
)
from vueterrain.acquisition.http import (
    ALLOWED_HOSTS,
    USER_AGENT,
    AcquisitionError,
    HostNotAllowedError,
    HttpClient,
    NetworkUnavailableError,
    ServiceExceptionError,
    default_client,
)
from vueterrain.acquisition.panoramax import Panoramax360, find_nearest_360
from vueterrain.acquisition.pipeline import AcquisitionResult, acquire, acquire_scene
from vueterrain.acquisition.sources import Sources, load_sources

__all__ = [
    "ALLOWED_HOSTS",
    "USER_AGENT",
    "AcquisitionError",
    "AcquisitionResult",
    "DiskCache",
    "GeoplateformeElevationProvider",
    "GeoplateformeOrthoProvider",
    "HostNotAllowedError",
    "HttpClient",
    "NetworkUnavailableError",
    "Panoramax360",
    "ServiceExceptionError",
    "Sources",
    "acquire",
    "acquire_scene",
    "default_client",
    "find_nearest_360",
    "load_sources",
]
