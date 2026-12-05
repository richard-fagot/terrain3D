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
from vueterrain.viewshed.raycast import is_full_turn
from vueterrain.viewshed.render import (
    NATURAL_STYLE,
    PANORAMA_STYLE,
    RayMarchRenderer,
    RenderStyle,
    exit_distance,
    place_object,
    place_viewpoint,
)
from vueterrain.viewshed.view import (
    DEFAULT_RELIEF,
    DEFAULT_VIEW_EL_MAX_DEG,
    DEFAULT_VIEW_EL_MIN_DEG,
    DEFAULT_VIEW_MARGIN_DEG,
    DEFAULT_VIEW_RES_DEG,
    RELIEF_MODES,
    ViewFrame,
    bare_earth_scene,
    first_visible_object_azimuth,
    render_scene_for,
    validate_relief,
    validate_view_field,
    view_frames,
    view_spec,
)

__all__ = [
    "DEFAULT_RELIEF",
    "DEFAULT_VIEW_EL_MAX_DEG",
    "DEFAULT_VIEW_EL_MIN_DEG",
    "DEFAULT_VIEW_MARGIN_DEG",
    "DEFAULT_VIEW_RES_DEG",
    "NATURAL_STYLE",
    "PANORAMA_STYLE",
    "RELIEF_MODES",
    "RenderStyle",
    "ViewFrame",
    "bare_earth_scene",
    "first_visible_object_azimuth",
    "render_scene_for",
    "validate_relief",
    "validate_view_field",
    "view_frames",
    "view_spec",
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
    "is_full_turn",
    "meridian_convergence_deg",
    "place_object",
    "place_viewpoint",
    "true_to_grid_azimuth",
]
