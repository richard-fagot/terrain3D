"""Horizon lointain (courbure + réfraction) : calcul, CSV, PNG."""

from vueterrain.horizon.compute import (
    NO_DATA_ELEVATION_DEG,
    RayHorizonComputer,
    combined_horizon,
    exit_distance,
    eye_altitude,
    horizon_elevation_angle,
    layer_min_distances,
    reach_distance,
)
from vueterrain.horizon.io import (
    horizon_to_image,
    horizon_to_png,
    provenance_lines,
    read_horizon_csv,
    ui_font,
    write_horizon_csv,
)
from vueterrain.horizon.sampling import GridSampler, curvature_drop, ray_distances

__all__ = [
    "NO_DATA_ELEVATION_DEG",
    "GridSampler",
    "RayHorizonComputer",
    "combined_horizon",
    "curvature_drop",
    "exit_distance",
    "eye_altitude",
    "horizon_elevation_angle",
    "horizon_to_image",
    "horizon_to_png",
    "layer_min_distances",
    "provenance_lines",
    "ray_distances",
    "reach_distance",
    "read_horizon_csv",
    "ui_font",
    "write_horizon_csv",
]
