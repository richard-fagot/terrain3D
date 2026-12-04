"""Orchestration de l'analyse d'impact visuel (API appelée telle quelle par l'UI et la CLI).

`run_analysis(scene, viewpoints, objects, out_dir)` :

1. pose les points de vue et les objets sur le MNT (`ground_z`, `base_z`) ;
2. par point de vue : horizon (`horizon_<pv>.csv/.png`), panorama de référence et avec objets
   (`panorama_avant/apres/diff[_<pv>].png`, zoom secteur, buffers `.npz`), métriques ;
3. carte de chaleur optionnelle pour un objet (`heatmap_<objet>.tif/.png`), top 5 validé ;
4. contrôle Panoramax optionnel (`panoramax_controle[_<pv>].jpg`) ;
5. rapport HTML autonome (`rapport.html`).

Aucun accès réseau : les photos Panoramax sont fournies par l'appelant
(`find_control_photos` ou `acquire(..., with_panoramax=True)`).
"""

from __future__ import annotations

import time
import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from vueterrain.analysis.attributions import attributions_for, scene_provenance
from vueterrain.analysis.geotiff import write_float_geotiff
from vueterrain.analysis.images import (
    diff_image,
    heatmap_overlay,
    panorama_image,
    save_png,
    sector_crop,
)
from vueterrain.analysis.panoramax import PanoramaxCheck, panoramax_control
from vueterrain.domain import (
    HeatmapResult,
    HorizonProfile,
    ImpactParams,
    ObjectMetrics,
    PanoramaBuffers,
    PanoramaSpec,
    Provenance,
    Raster,
    SceneObject,
    Sector,
    TerrainScene,
    Viewpoint,
)
from vueterrain.domain.protocols import ProgressCallback
from vueterrain.horizon import (
    GridSampler,
    combined_horizon,
    horizon_to_png,
    reach_distance,
    write_horizon_csv,
)
from vueterrain.viewshed import (
    PanoramaImpactEvaluator,
    ProjectionHeatmapComputer,
    RayMarchRenderer,
    in_sector_xy,
    meridian_convergence_deg,
)
from vueterrain.viewshed.render import place_object

if TYPE_CHECKING:
    from vueterrain.acquisition import Panoramax360


def make_sector(
    az_start: float, az_end: float, params: ImpactParams | None = None, label: str = ""
) -> Sector:
    """Secteur d'intérêt avec la décroissance par défaut `ImpactParams.sector_falloff_deg`.

    C'est l'unique usage de `sector_falloff_deg` : les constructeurs de secteurs de l'UI et
    de la CLI passent par ici ; un `Sector` construit à la main garde son propre falloff.
    """
    p = params or ImpactParams()
    return Sector(float(az_start), float(az_end), p.sector_falloff_deg, label)


@dataclass(frozen=True, slots=True)
class RingInfo:
    """Anneau de rendu : rôle, résolution, nature de surface (MNS/MNT) et sources."""

    role: str
    resolution_m: float
    surface: str  # "MNS (sursol inclus)", "MNT (sol nu)", "mixte"
    sources: str
    extent_m: float  # portée depuis le premier point de vue (m)


def surface_kind(r: Raster) -> str:
    """Nature de la surface d'après la provenance : MNS (sursol) ou MNT (sol nu)."""
    kinds = set()
    for p in r.provenance:
        txt = f"{p.source} {p.layer} {' '.join(p.notes)}".upper()
        if "COPERNICUS" in txt or "MNS" in txt or "DSM" in txt or "SURFACE" in txt:
            kinds.add("MNS")
        else:
            kinds.add("MNT")
    if kinds == {"MNS"}:
        return "MNS (sursol inclus)"
    if kinds == {"MNT"} or not kinds:
        return "MNT (sol nu)"
    return "mixte : MNT, complété par un MNS (Copernicus) dans les trous"


def ring_info(role: str, r: Raster, x: float, y: float) -> RingInfo:
    """Décrit un anneau de rendu : rôle, résolution, nature de surface et sources."""
    srcs = "; ".join(dict.fromkeys(f"{p.source} [{p.layer}]" for p in r.provenance)) or "?"
    return RingInfo(role, r.res, surface_kind(r), srcs, reach_distance(r.bbox, x, y))


@dataclass(slots=True)
class ViewpointResult:
    """Résultats d'un point de vue : horizon, panoramas et métriques."""

    viewpoint: Viewpoint  # posé sur le MNT
    horizon: HorizonProfile | None
    reference: PanoramaBuffers
    with_objects: PanoramaBuffers
    metrics: list[ObjectMetrics]


@dataclass(slots=True)
class AnalysisResult:
    """Résultat de `run_analysis` : fichiers produits, métriques, heatmap, contrôles."""

    out_dir: Path
    viewpoints: list[Viewpoint]
    objects: list[SceneObject]
    params: ImpactParams
    metrics: list[ObjectMetrics] = field(default_factory=list)
    per_viewpoint: dict[str, ViewpointResult] = field(default_factory=dict)
    files: dict[str, Path] = field(default_factory=dict)
    heatmap: HeatmapResult | None = None
    heatmap_object: SceneObject | None = None
    heatmap_initial_score: float | None = None
    panoramax: list[PanoramaxCheck] = field(default_factory=list)
    provenance: list[tuple[str, Provenance]] = field(default_factory=list)
    attributions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    report: Path | None = None
    convergence_deg: dict[str, float] = field(default_factory=dict)  # γ par point de vue
    rings: list[RingInfo] = field(default_factory=list)  # anneaux de rendu (scène + cascade)
    horizon_cascade: str = ""
    # Détails du top N de la heatmap (alignés sur `heatmap.best`) : visibilité sans
    # pondération, angle solide brut max sur les PV
    heatmap_best_details: list[dict[str, float | bool]] = field(default_factory=list)
    heatmap_in_sector_count: int = 0  # positions candidates (non exclues) dans un secteur
    heatmap_zero_in_sector: int = 0  # dont score estimé nul
    heatmap_initial_in_sector: bool | None = None

    def metrics_for(self, object_id: str) -> list[ObjectMetrics]:
        """Métriques de l'objet `object_id`, tous points de vue confondus."""
        return [m for m in self.metrics if m.object_id == object_id]

    def weighted_score(self, object_id: str) -> float:
        """Score de l'objet moyenné sur les points de vue (poids `Viewpoint.weight`)."""
        w = {v.id: v.weight for v in self.viewpoints}
        ms = self.metrics_for(object_id)
        tot = sum(w[m.viewpoint_id] for m in ms)
        return sum(w[m.viewpoint_id] * m.score for m in ms) / tot if tot > 0 else 0.0


def place_viewpoints(
    scene: TerrainScene, viewpoints: Sequence[Viewpoint], dems: Sequence[Raster]
) -> tuple[list[Viewpoint], list[str]]:
    """Renseigne `ground_z` (MNT, sinon relief lointain) ; avertit hors de la grille."""
    out: list[Viewpoint] = []
    msgs: list[str] = []
    for v in viewpoints:
        inside = scene.dtm.bbox.contains(v.x, v.y)
        if not inside:
            msgs.append(
                f"Point de vue {v.id} ({v.x:.1f}, {v.y:.1f}) hors de la grille de la scène : "
                "premier plan incomplet, altitude lue sur le relief lointain si besoin"
            )
        if v.ground_z is None:
            z = float("nan")
            if inside:
                z = float(scene.dtm.sample(v.x, v.y)[0])
            for dem in dems if np.isnan(z) else ():
                z = float(GridSampler(dem).bilinear(np.array([v.x]), np.array([v.y]))[0])
                if not np.isnan(z):
                    break
            if np.isnan(z):
                raise ValueError(f"Point de vue {v.id} : aucune altitude disponible")
            v = v.with_ground(z)
        out.append(v)
    return out, msgs


def _resolve_template(
    heatmap_for: str | SceneObject | None, objects: Sequence[SceneObject]
) -> SceneObject | None:
    if heatmap_for is None:
        return None
    if isinstance(heatmap_for, SceneObject):
        return heatmap_for
    for o in objects:
        if o.id == heatmap_for:
            return o
    raise ValueError(f"heatmap_for : objet « {heatmap_for} » inconnu")


def run_analysis(
    scene: TerrainScene,
    viewpoints: Sequence[Viewpoint],
    objects: Sequence[SceneObject],
    out_dir: str | Path,
    params: ImpactParams = ImpactParams(),  # noqa: B008 (dataclass gelée, immuable)
    heatmap_for: str | SceneObject | None = None,
    panoramax: Mapping[str, Panoramax360 | None] | None = None,
    progress: ProgressCallback | None = None,
    *,
    spec: PanoramaSpec | None = None,
    far_dems: Sequence[Raster] | None = None,
    heatmap_step_m: float = 1.0,
    max_slope_pct: float = 15.0,
    camera_height_m: float = 2.0,
    heatmap_min_separation_m: float = 10.0,
    panoramax_max_distance_m: float = 1_000.0,
    write_report: bool = True,
    embed_images: bool = True,
) -> AnalysisResult:
    """Analyse complète ; voir la docstring du module.

    * `heatmap_for` : id d'un objet de `objects` (sa position = position initiale) ou un
      `SceneObject` gabarit.
    * `panoramax` : {id de point de vue: photo ou None} (None = pas de contrôle demandé).
    * `far_dems` : cascade de DEM lointains (du plus fin au plus grossier) ; défaut
      `(*scene.mid_dems, scene.far_dem)`.
    * Azimuts : nord du quadrillage Lambert-93 ; la convergence γ de chaque point de vue est
      fournie (`AnalysisResult.convergence_deg`, azimut vrai = azimut L93 + γ).
    * `progress(étape, fraction 0..1)`.
    """
    t_all = time.perf_counter()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    spec = spec or PanoramaSpec()
    renderer = RayMarchRenderer()
    evaluator = PanoramaImpactEvaluator()
    dems = renderer.far_dems(scene, far_dems)

    def report_progress(step: str, frac: float) -> None:
        if progress:
            progress(step, min(max(frac, 0.0), 1.0))

    extra = [(f"Anneau intermédiaire ({d.res:g} m)", d) for d in dems if d is not scene.far_dem]
    provenance = scene_provenance(scene, extra)
    attrib = attributions_for((p for _, p in provenance))
    vps, msgs = place_viewpoints(scene, viewpoints, dems)
    objs = [place_object(scene, o) for o in objects]
    res = AnalysisResult(out, vps, objs, params, provenance=provenance, attributions=attrib)
    res.warnings.extend(scene.warnings)
    res.warnings.extend(msgs)
    if vps:
        x0, y0 = vps[0].x, vps[0].y
        res.rings.append(
            RingInfo(
                "Scène (zone proche)",
                scene.dsm.res,
                "MNS (sursol inclus) ; objets posés sur le MNT",
                "; ".join(dict.fromkeys(f"{p.source} [{p.layer}]" for p in scene.dsm.provenance))
                or "?",
                reach_distance(scene.dsm.bbox, x0, y0),
            )
        )
        for d in dems:
            role = "Relief lointain" if d is scene.far_dem else "Anneau intermédiaire"
            res.rings.append(ring_info(role, d, x0, y0))
    hz_desc = " -> ".join(
        [f"MNT scène {scene.dtm.res:g} m"] + [f"{d.res:g} m ({surface_kind(d)})" for d in dems]
    )
    res.horizon_cascade = hz_desc
    multi = len(vps) > 1
    n_steps = len(vps) + (1 if heatmap_for is not None else 0) + 1

    for k, vp in enumerate(vps):
        sfx = f"_{vp.id}" if multi else ""
        base = k / n_steps
        # Horizon : MNT de la scène puis cascade (*mid_dems, far_dem)
        t0 = time.perf_counter()
        report_progress(f"horizon {vp.id}", base)
        hz_dems = [scene.dtm, *dems]
        horizon = combined_horizon(hz_dems, vp, spec.az_res_deg)
        hz_prov = [p for r in hz_dems for p in r.provenance]
        gamma = meridian_convergence_deg(vp.x, vp.y)
        res.convergence_deg[vp.id] = gamma
        res.files[f"horizon_csv:{vp.id}"] = write_horizon_csv(
            horizon, out / f"horizon_{vp.id}.csv", hz_prov, vp, attrib, gamma, hz_desc
        )
        res.files[f"horizon_png:{vp.id}"] = horizon_to_png(
            horizon,
            out / f"horizon_{vp.id}.png",
            attributions=attrib,
            note=f"γ = {gamma:+.2f}° (az. vrai = az. + γ)",
        )
        res.timings[f"horizon:{vp.id}"] = time.perf_counter() - t0

        # Panoramas
        t0 = time.perf_counter()
        report_progress(f"panorama {vp.id}", base + 0.2 / n_steps)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            ref = renderer.render(scene, vp, spec, far_dems=dems)
        for w in caught:
            msg = str(w.message)
            if msg not in res.warnings:
                res.warnings.append(msg)
        after = renderer.composite_objects(ref, scene, vp, objs)
        res.timings[f"panorama:{vp.id}"] = time.perf_counter() - t0
        metrics = evaluator.evaluate(ref, after, objs, vp, params)
        res.metrics.extend(metrics)
        res.per_viewpoint[vp.id] = ViewpointResult(vp, horizon, ref, after, metrics)

        t0 = time.perf_counter()
        report_progress(f"images {vp.id}", base + 0.6 / n_steps)
        title = (
            f"PV {vp.label or vp.id} – œil {vp.eye_z:.2f} m NGF – azimuts : nord du quadrillage "
            f"L93 (az. vrai = az. {gamma:+.2f}°)"
        )
        files = {
            "panorama_avant": panorama_image(ref, f"{title} – référence", attrib),
            "panorama_apres": panorama_image(after, f"{title} – avec objets", attrib),
            "panorama_diff": diff_image(ref, after, objs, f"{title} – objets surlignés", attrib),
        }
        for name, img in files.items():
            res.files[f"{name}:{vp.id}"] = save_png(img, out / f"{name}{sfx}.png", attrib)
        for i, s in enumerate(vp.sectors):
            sel = np.mod(spec.azimuths() - s.az_start, 360.0) <= np.mod(
                s.az_end - s.az_start, 360.0
            )
            hz_max = float(np.max(horizon.elevation_at(spec.azimuths()[sel]), initial=0.0))
            crop = sector_crop(
                after,
                s.az_start - 10.0,
                s.az_end + 10.0,
                el_lo=-4.0,
                el_hi=max(6.0, np.ceil(hz_max + 2.0)),
                title=f"{title} – secteur {s.az_start:g}°–{s.az_end:g}° (zoom ×3)",
                attributions=attrib,
            )
            key = f"panorama_secteur{i if i else ''}"
            res.files[f"{key}:{vp.id}"] = save_png(crop, out / f"{key}{sfx}.png", attrib)
        npz = out / f"panorama_buffers{sfx}.npz"
        np.savez_compressed(
            npz,
            depth_avant=ref.depth,
            ids_avant=ref.ids,
            depth_apres=after.depth,
            ids_apres=after.ids,
            azimuths_deg=spec.azimuths(),
            elevations_deg=spec.elevations(),
            object_ids=np.array([o.id for o in objs], dtype=str),
        )
        res.files[f"buffers:{vp.id}"] = npz
        res.timings[f"images:{vp.id}"] = time.perf_counter() - t0

    # Carte de chaleur
    template = _resolve_template(heatmap_for, objs)
    if template is not None:
        t0 = time.perf_counter()
        report_progress("carte de chaleur", len(vps) / n_steps)
        template = place_object(scene, template)
        refs = [res.per_viewpoint[v.id].reference for v in vps]
        hm = ProjectionHeatmapComputer(
            renderer=renderer, evaluator=evaluator, min_separation_m=heatmap_min_separation_m
        ).compute(
            scene,
            template,
            vps,
            refs,
            params,
            step_m=heatmap_step_m,
            max_slope_pct=max_slope_pct,
        )
        # Score de la position initiale : objet seul, rendu exact (comme la validation)
        wsum = sum(v.weight for v in vps)
        init = 0.0
        for v, r in zip(vps, refs, strict=True):
            b = renderer.composite_objects(r, scene, v, [template], with_color=False)
            init += v.weight * evaluator.evaluate(r, b, [template], v, params)[0].score
        res.heatmap_initial_score = init / wsum if wsum > 0 else 0.0
        res.heatmap, res.heatmap_object = hm, template
        res.heatmap_initial_in_sector = bool(
            in_sector_xy(np.array([template.x]), np.array([template.y]), vps)[0]
        )
        X, Y = hm.raster.cell_centers()
        valid = np.isfinite(hm.raster.data)
        sect = in_sector_xy(X, Y, vps) & valid
        res.heatmap_in_sector_count = int(sect.sum())
        res.heatmap_zero_in_sector = int((sect & (np.nan_to_num(hm.raster.data) < 0.005)).sum())
        for cand in hm.best:
            obj = template.moved_to(cand.x, cand.y, base_z=scene.ground_z(cand.x, cand.y))
            vis, sr = False, 0.0
            for v, rb in zip(vps, refs, strict=True):
                buf = renderer.composite_objects(rb, scene, v, [obj], with_color=False)
                m = evaluator.evaluate(rb, buf, [obj], v, params)[0]
                vis |= m.visible
                sr = max(sr, m.solid_angle_sr)
            res.heatmap_best_details.append({"visible": vis, "solid_angle_sr": sr})
        oid = template.id
        tags = {
            "VUETERRAIN_CONTENT": f"score d'impact 0-100 de l'objet {oid} ; NaN = exclu",
            "VUETERRAIN_EXCLUSIONS": ", ".join(f"{k}={v}" for k, v in hm.excluded_reasons.items()),
            "VUETERRAIN_ATTRIBUTION": " ; ".join(attrib),
        }
        res.files[f"heatmap_tif:{oid}"] = write_float_geotiff(
            hm.raster, out / f"heatmap_{oid}.tif", tags, "score"
        )
        img = heatmap_overlay(
            hm.raster,
            scene.ortho,
            vps,
            initial=template,
            initial_score=res.heatmap_initial_score,
            best=hm.best,
            template=template,
            title=f"Carte de chaleur – {template.name or oid} "
            f"({template.width:g}×{template.depth:g}×{template.height:g} m) – plus bas = mieux",
            attributions=attrib,
        )
        res.files[f"heatmap_png:{oid}"] = save_png(img, out / f"heatmap_{oid}.png", attrib)
        res.timings["heatmap"] = time.perf_counter() - t0
        best = min(
            (b.validated_score for b in hm.best if b.validated_score is not None), default=None
        )
        if best is not None and best >= res.heatmap_initial_score:
            res.notes.append(
                f"La heatmap ne trouve pas mieux que la position initiale ({best:.1f} ≥ "
                f"{res.heatmap_initial_score:.1f})"
            )

    # Contrôle Panoramax
    if panoramax is not None:
        t0 = time.perf_counter()
        report_progress("Panoramax", (n_steps - 1) / n_steps)
        for vp in vps:
            photo = panoramax.get(vp.id)
            if photo is None:
                res.notes.append(f"Panoramax : aucune photo 360° fournie pour le PV {vp.id}")
                continue
            sfx = f"_{vp.id}" if multi else ""
            try:
                chk = panoramax_control(
                    photo,
                    [*dems],
                    out / f"panoramax_controle{sfx}.jpg",
                    viewpoint_id=vp.id,
                    camera_height_m=camera_height_m,
                    max_conclusive_distance_m=panoramax_max_distance_m,
                )
            except (OSError, ValueError) as e:
                res.warnings.append(f"Panoramax : contrôle impossible pour {vp.id} : {e}")
                continue
            res.panoramax.append(chk)
            res.files[f"panoramax:{vp.id}"] = chk.path
            if "Panoramax" not in " ".join(res.attributions):
                res.attributions = attributions_for((p for _, p in provenance), panoramax=True)
        res.timings["panoramax"] = time.perf_counter() - t0

    res.timings["total_hors_rapport"] = time.perf_counter() - t_all
    if write_report:
        from vueterrain.analysis.report import write_report as _write

        t0 = time.perf_counter()
        report_progress("rapport", (n_steps - 0.5) / n_steps)
        res.report = _write(res, out / "rapport.html", embed_images=embed_images)
        res.files["rapport"] = res.report
        res.timings["rapport"] = time.perf_counter() - t0
    res.timings["total"] = time.perf_counter() - t_all
    report_progress("terminé", 1.0)
    return res
