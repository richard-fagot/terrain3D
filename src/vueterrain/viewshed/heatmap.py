"""Carte de chaleur de l'impact d'un objet type, sans rendu par position (SPEC §4.4).

Pour chaque position candidate (grille au pas `step_m`) et chaque point de vue :

1. les 8 coins de la boîte englobante sont projetés en (azimut, élévation) ; les azimuts
   sont « déroulés » autour de l'azimut du centre (passage 0/360 sans discontinuité) ;
2. le polygone angulaire est rastérisé colonne par colonne : bord haut = enveloppe
   supérieure des 4 arêtes du dessus, bord bas = enveloppe inférieure des 4 arêtes du dessous
   (les arêtes verticales sont verticales en équirectangulaire) ;
3. un pixel couvert est visible si la profondeur de référence dépasse une borne inférieure
   de la distance à l'objet (occlusion relief / végétation) ;
4. les mêmes grandeurs pondérées que `PanoramaImpactEvaluator` sont accumulées
   (`np.bincount` sur des tableaux « déroulés » de pixels, entièrement vectorisé) puis
   converties en score par `impact_score`.

Les meilleures positions sont ensuite validées par un rendu exact (composition analytique de
l'objet sur la référence, équivalente à un rendu complet).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from numpy.typing import NDArray

from vueterrain.domain import (
    ABOVE_GROUND_THRESHOLD_M,
    CandidatePosition,
    GeoTransform,
    HeatmapResult,
    ImpactParams,
    PanoramaBuffers,
    Raster,
    SceneObject,
    TerrainScene,
    Viewpoint,
)
from vueterrain.domain.protocols import ProgressCallback
from vueterrain.horizon import GridSampler
from vueterrain.viewshed.metrics import (
    PanoramaImpactEvaluator,
    ReferenceStats,
)
from vueterrain.viewshed.render import RayMarchRenderer, place_viewpoint

F64 = NDArray[np.float64]
I64 = NDArray[np.int64]


def impact_score_array(
    solid_w: F64,
    land_w: F64,
    hor_deg: F64,
    params: ImpactParams,
    horizon_saturation_deg: float | None = None,
) -> F64:
    """Version vectorisée de `impact_score`."""
    sat = params.solid_angle_saturation_sr
    c_s = np.minimum(1.0, solid_w / sat)
    c_l = np.minimum(1.0, land_w / sat)
    h_sat = horizon_saturation_deg or params.horizon_saturation_deg
    c_h = np.minimum(1.0, hor_deg / h_sat)
    wsum = params.w_landscape + params.w_horizon + params.w_solid_angle
    s = params.w_landscape * c_l + params.w_horizon * c_h + params.w_solid_angle * c_s
    return np.asarray(100.0 * s / wsum if wsum > 0 else np.zeros_like(s))


def slope_percent(dtm: Raster) -> Raster:
    z = np.asarray(dtm.data, dtype=np.float64)
    gy, gx = np.gradient(z, dtm.res)
    return Raster((100.0 * np.hypot(gx, gy)).astype(np.float32), dtm.transform, dtm.crs)


class ProjectionHeatmapComputer:
    """Implémentation de `HeatmapComputer` (projection des coins, lecture des buffers)."""

    def __init__(
        self,
        renderer: RayMarchRenderer | None = None,
        evaluator: PanoramaImpactEvaluator | None = None,
        n_validate: int = 5,
        min_separation_m: float | None = None,
        viewpoint_clearance_m: float = 1.0,
        above_ground_threshold_m: float = ABOVE_GROUND_THRESHOLD_M,
        chunk_pixels: int = 4_000_000,
    ) -> None:
        self.renderer = renderer or RayMarchRenderer()
        self.evaluator = evaluator or PanoramaImpactEvaluator()
        self.n_validate = n_validate
        self.min_separation_m = min_separation_m
        self.viewpoint_clearance_m = viewpoint_clearance_m
        self.above_ground_threshold_m = above_ground_threshold_m
        self.chunk_pixels = chunk_pixels

    # ------------------------------------------------------------------ API
    def compute(
        self,
        scene: TerrainScene,
        template: SceneObject,
        viewpoints: Sequence[Viewpoint],
        references: Sequence[PanoramaBuffers],
        params: ImpactParams,
        step_m: float = 1.0,
        max_slope_pct: float = 15.0,
        progress: ProgressCallback | None = None,
    ) -> HeatmapResult:
        if len(viewpoints) != len(references) or not viewpoints:
            raise ValueError("Il faut autant de panoramas de référence que de points de vue (>0)")
        vps = [place_viewpoint(scene, v) for v in viewpoints]
        bb = scene.dtm.bbox
        cols = int(math.floor(bb.width / step_m + 1e-9))
        rows = int(math.floor(bb.height / step_m + 1e-9))
        grid = Raster(
            np.full((rows, cols), np.nan, np.float32), GeoTransform(bb.xmin, bb.ymax, step_m)
        )
        X, Y = grid.cell_centers()
        cx, cy = X.ravel(), Y.ravel()
        n = cx.size

        # Emprise relative (4 coins de la boîte englobante) + points de contrôle au sol
        unit = template.moved_to(0.0, 0.0, base_z=0.0)
        quad = unit.bounding_corners()[:4, :2]
        mids = 0.5 * (quad + np.roll(quad, -1, axis=0))
        probes = np.vstack([[0.0, 0.0], quad, mids])  # (9, 2)
        circum = float(np.hypot(quad[:, 0], quad[:, 1]).max())
        px = cx[:, None] + probes[None, :, 0]
        py = cy[:, None] + probes[None, :, 1]

        reasons: dict[str, int] = {}
        excluded = np.zeros(n, bool)

        def exclude(name: str, mask: NDArray[np.bool_]) -> None:
            new = mask & ~excluded
            if new.any():
                reasons[name] = reasons.get(name, 0) + int(new.sum())
            excluded[:] |= mask

        dtm_s = GridSampler(scene.dtm)
        zp = dtm_s.bilinear(px, py)
        exclude("hors_emprise", np.isnan(zp).any(axis=1))
        near_vp = np.zeros(n, bool)
        for v in vps:
            near_vp |= np.hypot(cx - v.x, cy - v.y) <= circum + self.viewpoint_clearance_m
        exclude("point_de_vue", near_vp)
        slope = GridSampler(slope_percent(scene.dtm)).nearest(px, py)
        exclude("pente", np.nan_to_num(slope, nan=np.inf).max(axis=1) > max_slope_pct)
        chm = GridSampler(scene.canopy_height()).bilinear(px, py)
        exclude("sursol", np.nan_to_num(chm, nan=0.0).max(axis=1) > self.above_ground_threshold_m)

        valid = np.nonzero(~excluded)[0]
        base_z = zp[valid, 0]
        wsum = float(sum(v.weight for v in vps))
        if wsum <= 0:
            raise ValueError("La somme des poids des points de vue doit être > 0")
        combined = np.zeros(valid.size)
        for k, (v, ref) in enumerate(zip(vps, references, strict=True)):
            if progress:
                progress(f"heatmap PV {v.id}", k / (len(vps) + 1))
            s = self.project_scores(
                cx[valid], cy[valid], base_z, quad, template.height, v, ref, params
            )
            combined += v.weight * s
        combined /= wsum
        flat = grid.data.ravel()
        flat[valid] = combined.astype(np.float32)

        if progress:
            progress("validation des meilleures positions", len(vps) / (len(vps) + 1))
        best = self._validate(
            scene, template, vps, references, params, cx[valid], cy[valid], base_z, combined
        )
        if progress:
            progress("terminé", 1.0)
        return HeatmapResult(template.id, grid, best, reasons)

    # ------------------------------------------------------------------ noyau
    def project_scores(
        self,
        x: F64,
        y: F64,
        base_z: F64,
        quad: F64,
        height: float,
        viewpoint: Viewpoint,
        reference: PanoramaBuffers,
        params: ImpactParams,
    ) -> F64:
        """Score estimé (0-100) de l'objet posé en chaque (x, y, base_z), vu de `viewpoint`."""
        spec = reference.spec
        H, W = spec.height, spec.width
        stats = ReferenceStats.from_reference(reference, viewpoint, params)
        ref_depth = reference.depth.astype(np.float64)
        n = x.size
        if n == 0:
            return np.zeros(0)
        ex, ey, ez = viewpoint.x, viewpoint.y, viewpoint.eye_z
        dx = x[:, None] + quad[None, :, 0] - ex  # (n, 4)
        dy = y[:, None] + quad[None, :, 1] - ey
        hd = np.hypot(dx, dy)
        zb = base_z - ez
        zt = zb + height
        el_b = np.degrees(np.arctan2(zb[:, None], hd))
        el_t = np.degrees(np.arctan2(zt[:, None], hd))
        az_c = np.degrees(np.arctan2(x - ex, y - ey))
        az = az_c[:, None] + np.mod(np.degrees(np.arctan2(dx, dy)) - az_c[:, None] + 180.0, 360.0)
        az -= 180.0
        # Borne inférieure de la distance œil -> objet (test d'occlusion)
        circum = float(np.hypot(quad[:, 0], quad[:, 1]).max())
        h_lo = np.maximum(np.hypot(x - ex, y - ey) - circum, 0.0)
        v_lo = np.where((zb <= 0) & (zt >= 0), 0.0, np.minimum(np.abs(zb), np.abs(zt)))
        d_near = np.hypot(h_lo, v_lo)

        # Colonnes couvertes (coordonnées de colonne déroulées, modulo W à la lecture)
        a_min, a_max = az.min(axis=1), az.max(axis=1)
        c_lo = np.ceil((a_min - spec.az_start_deg) / spec.az_res_deg - 0.5).astype(np.int64)
        c_hi = np.floor((a_max - spec.az_start_deg) / spec.az_res_deg - 0.5).astype(np.int64)
        ncols = np.clip(c_hi - c_lo + 1, 0, W)
        cand = np.repeat(np.arange(n), ncols)
        start = np.repeat(np.cumsum(ncols) - ncols, ncols)
        col_u = c_lo[cand] + (np.arange(cand.size) - start)
        az_col = spec.az_start_deg + (col_u + 0.5) * spec.az_res_deg

        # Enveloppes haute (arêtes du dessus) et basse (arêtes du dessous)
        upper = np.full(cand.size, -np.inf)
        lower = np.full(cand.size, np.inf)
        for k in range(4):
            k2 = (k + 1) % 4
            a0, a1 = az[cand, k], az[cand, k2]
            span = a1 - a0
            inside = (az_col >= np.minimum(a0, a1) - 1e-9) & (az_col <= np.maximum(a0, a1) + 1e-9)
            with np.errstate(divide="ignore", invalid="ignore"):
                f = np.where(np.abs(span) > 1e-12, (az_col - a0) / span, 0.0)
            f = np.clip(f, 0.0, 1.0)
            et = el_t[cand, k] + f * (el_t[cand, k2] - el_t[cand, k])
            eb = el_b[cand, k] + f * (el_b[cand, k2] - el_b[cand, k])
            upper = np.where(inside, np.maximum(upper, et), upper)
            lower = np.where(inside, np.minimum(lower, eb), lower)
        ok = np.isfinite(upper) & np.isfinite(lower)
        r_top = np.ceil((spec.el_max_deg - upper) / spec.el_res_deg - 0.5)
        r_bot = np.floor((spec.el_max_deg - lower) / spec.el_res_deg - 0.5)
        r_top = np.clip(np.where(ok, r_top, 0), 0, H - 1).astype(np.int64)
        r_bot = np.clip(np.where(ok, r_bot, -1), -1, H - 1).astype(np.int64)
        nrows = np.where(ok, np.maximum(r_bot - r_top + 1, 0), 0)
        col = np.mod(col_u, W)
        w_col = stats.col_weight[col]

        # Ligne d'horizon : r_s - 1 (ciel) et r_s couverts, r_s visible
        rs = stats.skyline_row[col]
        rs_c = np.clip(rs, 0, H - 1)
        hmask = (rs > 0) & (r_top <= rs - 1) & (r_bot >= rs) & (ref_depth[rs_c, col] > d_near[cand])
        hor_deg = np.bincount(cand, weights=w_col * hmask, minlength=n) * spec.az_res_deg

        # Pixels : expansion par paquets bornés
        solid_w = np.zeros(n)
        land_w = np.zeros(n)
        cum = np.cumsum(nrows)
        e0 = 0
        while e0 < cand.size:
            base = cum[e0 - 1] if e0 > 0 else 0
            e1 = int(np.searchsorted(cum, base + self.chunk_pixels, side="right"))
            e1 = max(e1, e0 + 1)
            ent = np.arange(e0, e1)
            nr = nrows[ent]
            if nr.sum() > 0:
                pe = np.repeat(ent, nr)
                pstart = np.repeat(np.cumsum(nr) - nr, nr)
                prow = r_top[pe] + (np.arange(pe.size) - pstart)
                pcol = col[pe]
                pc = cand[pe]
                vis = ref_depth[prow, pcol] > d_near[pc]
                wgt = stats.pixel_sr[prow] * w_col[pe] * vis
                solid_w += np.bincount(pc, weights=wgt, minlength=n)
                land_w += np.bincount(pc, weights=wgt * stats.landscape[prow, pcol], minlength=n)
            e0 = e1
        return impact_score_array(
            solid_w, land_w, hor_deg, params
        )

    # ------------------------------------------------------------------ validation
    def _validate(
        self,
        scene: TerrainScene,
        template: SceneObject,
        vps: Sequence[Viewpoint],
        references: Sequence[PanoramaBuffers],
        params: ImpactParams,
        x: F64,
        y: F64,
        base_z: F64,
        scores: F64,
    ) -> list[CandidatePosition]:
        if x.size == 0 or self.n_validate <= 0:
            return []
        quad = template.moved_to(0.0, 0.0, base_z=0.0).bounding_corners()[:4, :2]
        sep = self.min_separation_m
        if sep is None:
            sep = float(2 * np.hypot(quad[:, 0], quad[:, 1]).max())
        order = np.argsort(scores, kind="stable")
        picked: list[int] = []
        for i in order:
            if all(math.hypot(x[i] - x[j], y[i] - y[j]) >= sep for j in picked):
                picked.append(int(i))
                if len(picked) >= self.n_validate:
                    break
        wsum = float(sum(v.weight for v in vps))
        out: list[CandidatePosition] = []
        for i in picked:
            obj = template.moved_to(float(x[i]), float(y[i]), base_z=float(base_z[i]))
            total = 0.0
            for v, ref in zip(vps, references, strict=True):
                buf = self.renderer.composite_objects(ref, scene, v, [obj], with_color=False)
                m = self.evaluator.evaluate(ref, buf, [obj], v, params)[0]
                total += v.weight * m.score
            out.append(CandidatePosition(float(x[i]), float(y[i]), float(scores[i]), total / wsum))
        out.sort(key=lambda c: c.validated_score if c.validated_score is not None else c.score)
        return out
