"""Analyse d'impact de bout en bout : orchestration, images, GeoTIFF, Panoramax, rapport HTML."""

from vueterrain.analysis.attributions import (
    ALL_ATTRIBUTIONS,
    ATTRIBUTION_COPERNICUS,
    ATTRIBUTION_IGN,
    ATTRIBUTION_OSM,
    ATTRIBUTION_PANORAMAX,
)
from vueterrain.analysis.panoramax import PanoramaxCheck, find_control_photos, panoramax_control
from vueterrain.analysis.report import render_report, write_report
from vueterrain.analysis.run import (
    AnalysisResult,
    RingInfo,
    ViewpointResult,
    make_sector,
    run_analysis,
)
from vueterrain.viewshed.north import (
    grid_to_true_azimuth,
    meridian_convergence_deg,
    true_to_grid_azimuth,
)

__all__ = [
    "ALL_ATTRIBUTIONS",
    "ATTRIBUTION_COPERNICUS",
    "ATTRIBUTION_IGN",
    "ATTRIBUTION_OSM",
    "ATTRIBUTION_PANORAMAX",
    "AnalysisResult",
    "PanoramaxCheck",
    "RingInfo",
    "ViewpointResult",
    "find_control_photos",
    "grid_to_true_azimuth",
    "make_sector",
    "meridian_convergence_deg",
    "panoramax_control",
    "render_report",
    "run_analysis",
    "true_to_grid_azimuth",
    "write_report",
]
