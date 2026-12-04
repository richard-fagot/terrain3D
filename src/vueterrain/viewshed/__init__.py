"""Rendu panoramique (buffers profondeur / ID / couleur), métriques d'impact, heatmap."""

from vueterrain.viewshed.heatmap import (
    ProjectionHeatmapComputer,
    impact_score_array,
    in_sector_xy,
)
from vueterrain.viewshed.metrics import (
    DEFAULT_HORIZON_SATURATION_DEG,
    PanoramaImpactEvaluator,
    ReferenceStats,
    circular_extent_cols,
    impact_score,
)
from vueterrain.viewshed.north import (
    grid_to_true_azimuth,
    meridian_convergence_deg,
    true_to_grid_azimuth,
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
    "grid_to_true_azimuth",
    "impact_score",
    "impact_score_array",
    "in_sector_xy",
    "meridian_convergence_deg",
    "place_object",
    "place_viewpoint",
    "true_to_grid_azimuth",
]
