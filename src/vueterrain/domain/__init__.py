"""Modèles purs du domaine (aucune I/O). Contrat partagé par tous les modules."""

from vueterrain.domain.geometry import DEFAULT_CRS, Bbox, LocalFrame
from vueterrain.domain.impact import (
    EARTH_RADIUS_M,
    REFRACTION_K,
    CandidatePosition,
    HeatmapResult,
    HorizonProfile,
    ImpactParams,
    ObjectMetrics,
)
from vueterrain.domain.objects import ObjectShape, SceneObject
from vueterrain.domain.panorama import PanoramaBuffers, PanoramaSpec, SurfaceClass
from vueterrain.domain.raster import GeoTransform, Provenance, Raster, SurfaceKind
from vueterrain.domain.scene import ABOVE_GROUND_THRESHOLD_M, Session, TerrainScene
from vueterrain.domain.viewpoint import (
    EYE_HEIGHT_SEATED,
    EYE_HEIGHT_STANDING,
    Sector,
    Viewpoint,
    angular_distance_to_arc,
    normalize_azimuth,
)

__all__ = [
    "ABOVE_GROUND_THRESHOLD_M",
    "DEFAULT_CRS",
    "EARTH_RADIUS_M",
    "EYE_HEIGHT_SEATED",
    "EYE_HEIGHT_STANDING",
    "REFRACTION_K",
    "Bbox",
    "CandidatePosition",
    "GeoTransform",
    "HeatmapResult",
    "HorizonProfile",
    "ImpactParams",
    "LocalFrame",
    "ObjectMetrics",
    "ObjectShape",
    "PanoramaBuffers",
    "PanoramaSpec",
    "Provenance",
    "Raster",
    "SceneObject",
    "Sector",
    "Session",
    "SurfaceClass",
    "SurfaceKind",
    "TerrainScene",
    "Viewpoint",
    "angular_distance_to_arc",
    "normalize_azimuth",
]
