"""Résultats d'analyse : horizon, métriques d'impact, carte de chaleur."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray

from vueterrain.domain.raster import Raster

EARTH_RADIUS_M = 6_371_000.0
REFRACTION_K = 0.13


@dataclass(frozen=True, slots=True)
class HorizonProfile:
    """Horizon depuis un point de vue : pour chaque azimut, élévation max et distance de crête."""

    viewpoint_id: str
    azimuths_deg: NDArray[np.float64]  # (N,)
    elevations_deg: NDArray[np.float64]  # (N,), corrigées courbure + réfraction
    distances_m: NDArray[np.float64]  # (N,), distance horizontale de la crête
    max_distance_m: float = 50_000.0
    refraction_k: float = REFRACTION_K

    def elevation_at(self, az_deg: NDArray[np.float64]) -> NDArray[np.float64]:
        """Interpolation circulaire de l'élévation d'horizon."""
        az = np.concatenate([self.azimuths_deg - 360, self.azimuths_deg, self.azimuths_deg + 360])
        el = np.tile(self.elevations_deg, 3)
        return np.interp(np.mod(az_deg, 360.0), az, el)


@dataclass(frozen=True, slots=True)
class ImpactParams:
    """Paramètres du score (formule : voir docs/adr, ADR « score d'impact »)."""

    landscape_depth_m: float = 150.0  # au-delà = « paysage »
    sector_falloff_deg: float = 30.0  # défaut pour les secteurs créés par l'UI/CLI
    # Pondérations des composantes du score (somme normalisée à l'usage).
    w_landscape: float = 0.5
    w_horizon: float = 0.3
    w_solid_angle: float = 0.2
    # Angle solide qui donne la composante « emprise » = 1 (saturation), en sr.
    solid_angle_saturation_sr: float = 0.05
    # Longueur de ligne d'horizon masquée (°, pondérée secteur) qui donne la composante = 1.
    horizon_saturation_deg: float = 10.0

    def __post_init__(self) -> None:
        """Valide les saturations (> 0) et les poids du score (>= 0)."""
        if self.solid_angle_saturation_sr <= 0 or self.horizon_saturation_deg <= 0:
            raise ValueError("Les saturations du score doivent être > 0")
        if min(self.w_landscape, self.w_horizon, self.w_solid_angle) < 0:
            raise ValueError("Les poids du score doivent être >= 0")
        if self.w_landscape + self.w_horizon + self.w_solid_angle <= 0:
            raise ValueError("La somme des poids du score doit être > 0")


@dataclass(frozen=True, slots=True)
class ObjectMetrics:
    """Métriques d'impact d'un objet depuis un point de vue (score 0–100 inclus)."""

    object_id: str
    viewpoint_id: str
    visible: bool
    solid_angle_sr: float  # angle solide visible (pixels de l'objet effectivement vus)
    az_extent_deg: float  # Δazimut des pixels visibles
    el_extent_deg: float  # Δélévation des pixels visibles
    landscape_masked_frac: float  # part du paysage (pondéré secteur) masquée, [0, 1]
    horizon_masked_frac: float  # part de la ligne d'horizon masquée dans les secteurs, [0, 1]
    sector_weight_mean: float  # poids secteur moyen des pixels de l'objet, [0, 1]
    score: float  # 0-100
    details: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CandidatePosition:
    """Position candidate de la heatmap : score estimé, score validé et indicateurs."""

    x: float
    y: float
    score: float  # score combiné multi-points de vue (0-100, plus bas = moins gênant)
    validated_score: float | None = None  # après rendu complet (top-N)
    occlusion_margin_deg: float | None = None  # marge angulaire sous la ligne de masque
    in_sector: bool | None = None  # objet dans un secteur d'intérêt (poids > 0) pour un PV


@dataclass(slots=True)
class HeatmapResult:
    """`raster.data` : score 0-100 par position candidate ; NaN = position exclue."""

    object_id: str
    raster: Raster
    best: list[CandidatePosition] = field(default_factory=list)
    excluded_reasons: dict[str, int] = field(default_factory=dict)  # ex. {"pente": 120}
