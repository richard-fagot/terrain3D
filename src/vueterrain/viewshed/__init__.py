"""Rendu panoramique (buffers profondeur / ID / couleur), métriques d'impact, heatmap."""

from vueterrain.viewshed.heatmap import ProjectionHeatmapComputer, impact_score_array
from vueterrain.viewshed.metrics import (
    DEFAULT_HORIZON_SATURATION_DEG,
    PanoramaImpactEvaluator,
    ReferenceStats,
    circular_extent_cols,
    impact_score,
)
from vueterrain.viewshed.render import (
    RayMarchRenderer,
    exit_distance,
    place_object,
    place_viewpoint,
)

__all__ = [
    "DEFAULT_HORIZON_SATURATION_DEG",
    "PanoramaImpactEvaluator",
    "ProjectionHeatmapComputer",
    "RayMarchRenderer",
    "ReferenceStats",
    "circular_extent_cols",
    "exit_distance",
    "impact_score",
    "impact_score_array",
    "place_object",
    "place_viewpoint",
]
