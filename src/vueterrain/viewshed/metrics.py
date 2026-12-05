"""Métriques d'impact visuel et score 0-100 (formule : docs/adr/0004-score-impact.md).

Notations (par pixel (r, c) du panorama) :
* Ω_r : angle solide du pixel (`PanoramaSpec.pixel_solid_angle`), w_c : poids secteur de
  l'azimut de la colonne (`Viewpoint.sector_weight`).
* L : « paysage » de la référence = profondeur > `landscape_depth_m` (ciel inclus, +inf)
  ou classe SKY / FAR_HORIZON.
* ligne d'horizon de la référence : par colonne, première ligne (depuis le haut) qui n'est
  pas du ciel, r_s ; elle est masquée si l'objet couvre r_s - 1 (ciel) ET r_s.

Composantes du score (toutes pondérées secteur, absolues donc comparables entre points de
vue et indépendantes de la largeur des secteurs) :
* C_s = min(1, Σ_obj w·Ω / Ω_sat)          emprise visible
* C_l = min(1, Σ_obj∩L w·Ω / Ω_sat)        paysage masqué
* C_h = min(1, Σ_cols masquées w·Δaz / H_sat)  ligne d'horizon masquée (degrés)
* score = 100 · (w_l·C_l + w_h·C_h + w_s·C_s) / (w_l + w_h + w_s)
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from vueterrain.domain import (
    HorizonProfile,
    ImpactParams,
    ObjectMetrics,
    PanoramaBuffers,
    PanoramaSpec,
    SceneObject,
    SurfaceClass,
    Viewpoint,
)
from vueterrain.viewshed.raycast import is_full_turn

F64 = NDArray[np.float64]
DEFAULT_HORIZON_SATURATION_DEG = ImpactParams().horizon_saturation_deg  # compat


def impact_score(
    weighted_solid_angle_sr: float,
    weighted_landscape_sr: float,
    weighted_horizon_deg: float,
    params: ImpactParams,
    horizon_saturation_deg: float | None = None,
) -> float:
    """Score 0-100 à partir des trois grandeurs pondérées secteur (voir ADR 0004)."""
    sat = params.solid_angle_saturation_sr
    c_s = min(1.0, weighted_solid_angle_sr / sat) if sat > 0 else 0.0
    c_l = min(1.0, weighted_landscape_sr / sat) if sat > 0 else 0.0
    h_sat = horizon_saturation_deg or params.horizon_saturation_deg
    c_h = min(1.0, weighted_horizon_deg / h_sat)
    wsum = params.w_landscape + params.w_horizon + params.w_solid_angle
    if wsum <= 0:
        return 0.0
    s = params.w_landscape * c_l + params.w_horizon * c_h + params.w_solid_angle * c_s
    return float(100.0 * s / wsum)


@dataclass(frozen=True, slots=True)
class ReferenceStats:
    """Grandeurs précalculées sur un panorama de référence (partagées métriques/heatmap)."""

    spec: PanoramaSpec
    pixel_sr: F64  # (H,)
    col_weight: F64  # (W,) poids secteur
    landscape: NDArray[np.bool_]  # (H, W)
    skyline_row: NDArray[np.int64]  # (W,) r_s, -1 si pas de transition dans la bande
    landscape_total_w: float  # Σ_L w·Ω
    horizon_total_w: float  # Σ_cols avec ligne d'horizon w

    @staticmethod
    def from_reference(
        reference: PanoramaBuffers, viewpoint: Viewpoint, params: ImpactParams
    ) -> ReferenceStats:
        """Statistiques de référence (horizon, paysage pondéré) d'un panorama sans objet."""
        spec = reference.spec
        pixel_sr = spec.pixel_solid_angle()
        w = viewpoint.sector_weight(spec.azimuths())
        ids = reference.ids
        landscape = (
            (reference.depth > params.landscape_depth_m)
            | (ids == SurfaceClass.SKY)
            | (ids == SurfaceClass.FAR_HORIZON)
        )
        not_sky = ids != SurfaceClass.SKY
        first = np.argmax(not_sky, axis=0)
        has = not_sky.any(axis=0) & (first > 0)
        skyline = np.where(has, first, -1).astype(np.int64)
        lw = float((landscape * pixel_sr[:, None] * w[None, :]).sum())
        hw = float(w[skyline >= 0].sum())
        return ReferenceStats(spec, pixel_sr, w, landscape, skyline, lw, hw)


def circular_extent_cols(cols: NDArray[np.int64], width: int) -> int:
    """Nombre de colonnes du plus petit arc circulaire contenant `cols`."""
    u = np.unique(cols)
    if u.size == 0:
        return 0
    if u.size == width:
        return width
    gaps = np.diff(np.concatenate([u, [u[0] + width]]))
    return int(width - (gaps.max() - 1))


class PanoramaImpactEvaluator:
    """Implémentation de `ImpactEvaluator` par lecture des buffers (ADR 0004)."""

    def evaluate(
        self,
        reference: PanoramaBuffers,
        with_objects: PanoramaBuffers,
        objects: Sequence[SceneObject],
        viewpoint: Viewpoint,
        params: ImpactParams,
        horizon: HorizonProfile | None = None,
    ) -> list[ObjectMetrics]:
        """`horizon` est inutilisé : la ligne d'horizon est lue dans la référence (qui contient
        déjà FAR_HORIZON si le rendu a reçu un horizon)."""
        if reference.spec != with_objects.spec:
            raise ValueError("Panoramas de spécifications différentes")
        stats = ReferenceStats.from_reference(reference, viewpoint, params)
        return [
            self.evaluate_mask(with_objects.object_mask(i), obj.id, viewpoint.id, stats, params)
            for i, obj in enumerate(objects)
        ]

    def evaluate_mask(
        self,
        mask: NDArray[np.bool_],
        object_id: str,
        viewpoint_id: str,
        stats: ReferenceStats,
        params: ImpactParams,
    ) -> ObjectMetrics:
        """Métriques d'un objet à partir de son masque de pixels dans le panorama."""
        spec = stats.spec
        if not mask.any():
            return ObjectMetrics(object_id, viewpoint_id, False, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        rows, cols = np.nonzero(mask)
        sr = stats.pixel_sr[rows]
        w = stats.col_weight[cols]
        solid = float(sr.sum())
        solid_w = float((sr * w).sum())
        land = stats.landscape[rows, cols]
        land_w = float((sr * w * land).sum())
        # ligne d'horizon
        rs = stats.skyline_row
        cand = np.nonzero(rs > 0)[0]
        covered = mask[rs[cand] - 1, cand] & mask[rs[cand], cand]
        hcols = cand[covered]
        hor_w_cols = float(stats.col_weight[hcols].sum())
        hor_w_deg = hor_w_cols * spec.az_res_deg
        if is_full_turn(spec):
            az_ext = circular_extent_cols(cols, spec.width) * spec.az_res_deg
        else:  # cadrage partiel : pas de repliement entre les bords
            az_ext = (int(np.max(cols)) - int(np.min(cols)) + 1) * spec.az_res_deg
        el_ext = (int(np.max(rows)) - int(np.min(rows)) + 1) * spec.el_res_deg
        land_frac = land_w / stats.landscape_total_w if stats.landscape_total_w > 0 else 0.0
        hor_frac = hor_w_cols / stats.horizon_total_w if stats.horizon_total_w > 0 else 0.0
        score = impact_score(solid_w, land_w, hor_w_deg, params)
        return ObjectMetrics(
            object_id=object_id,
            viewpoint_id=viewpoint_id,
            visible=True,
            solid_angle_sr=solid,
            az_extent_deg=float(az_ext),
            el_extent_deg=float(el_ext),
            landscape_masked_frac=float(land_frac),
            horizon_masked_frac=float(hor_frac),
            sector_weight_mean=float(solid_w / solid) if solid > 0 else 0.0,
            score=score,
            details={
                "solid_angle_weighted_sr": solid_w,
                "landscape_masked_weighted_sr": land_w,
                "horizon_masked_weighted_deg": hor_w_deg,
                "pixels": float(mask.sum()),
            },
        )
