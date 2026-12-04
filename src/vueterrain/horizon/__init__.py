"""Horizon lointain (courbure + réfraction) : calcul, CSV, PNG."""

from vueterrain.horizon.compute import (
    NO_DATA_ELEVATION_DEG,
    RayHorizonComputer,
    eye_altitude,
    horizon_elevation_angle,
)
from vueterrain.horizon.io import (
    horizon_to_image,
    horizon_to_png,
    read_horizon_csv,
    write_horizon_csv,
)
from vueterrain.horizon.sampling import GridSampler, curvature_drop, ray_distances

__all__ = [
    "NO_DATA_ELEVATION_DEG",
    "GridSampler",
    "RayHorizonComputer",
    "curvature_drop",
    "eye_altitude",
    "horizon_elevation_angle",
    "horizon_to_image",
    "horizon_to_png",
    "ray_distances",
    "read_horizon_csv",
    "write_horizon_csv",
]
