"""Orchestration de l'analyse d'impact visuel (API appelée telle quelle par l'UI et la CLI).

`run_analysis(scene, viewpoints, objects, out_dir)` :

1. pose les points de vue et les objets sur le MNT (`ground_z`, `base_z`) ;
2. par point de vue : horizon (`horizon_<pv>.csv/.png`), panorama 360° de référence et avec
   objets (buffers `panorama_buffers[_<pv>].npz`, base des métriques), métriques, et une **vue
   humaine** par secteur (`vue_<pv>_avant/apres/diff[_s2].png`, ADR 0011) ;
3. carte de chaleur optionnelle pour un objet (`heatmap_<objet>.tif/.png`), top 5 validé ;
4. contrôle Panoramax optionnel (`panoramax_controle[_<pv>].jpg`) ;
5. rapport HTML autonome (`rapport.html`).

Relief (ADR 0011) : `relief="sol"` (défaut) rend et évalue sur le MNT seul (scène dérivée
MNS := MNT) ; l'exclusion « sursol » de la heatmap utilise toujours le vrai MNS.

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
    heatmap_overlay,
    human_view_image,
    object_boxes,
    object_highlight,
    save_png,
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
    NATURAL_STYLE,
    PanoramaImpactEvaluator,
    ProjectionHeatmapComputer,
    RayMarchRenderer,
    ViewFrame,
    first_visible_object_azimuth,
    in_sector_xy,
    meridian_convergence_deg,
    render_scene_for,
    validate_relief,
    validate_view_field,
    view_frames,
    view_spec,
)
from vueterrain.viewshed.render import place_object
from vueterrain.viewshed.view import (
    DEFAULT_RELIEF,
    DEFAULT_VIEW_CENTER_DEG,
    DEFAULT_VIEW_EL_MAX_DEG,
    DEFAULT_VIEW_EL_MIN_DEG,
    DEFAULT_VIEW_MARGIN_DEG,
    DEFAULT_VIEW_RES_DEG,
)

RELIEF_LABELS = {
    "sol": "sol nu (MNT : arbres et bâti ignorés)",
    "sursol": "sursol (MNS : arbres et bâti inclus)",
}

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
    relief: str = DEFAULT_RELIEF  # "sol" (MNT seul) ou "sursol" (MNS), ADR 0011
    view_frames: dict[str, list[ViewFrame]] = field(default_factory=dict)  # cadrages des vues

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


def _view_title(vp: Viewpoint, fr: ViewFrame, relief: str) -> str:
    """Titre court d'une vue : point de vue, hauteur d'œil, secteur, relief."""
    if fr.sector is not None:
        a0, a1 = fr.sector.az_start % 360.0, fr.sector.az_end % 360.0
        sect = f"secteur {a0:g}°–{a1:g}°"
    else:
        sect = f"vue centrée sur {fr.center_deg:.0f}°"
    eye = f"{vp.eye_height:.2f}".replace(".", ",")
    rel = "sol nu" if relief == "sol" else "sursol"
    name = vp.label or vp.id
    # le libellé du point de vue porte souvent déjà la hauteur d'œil : pas de doublon
    # (« œil », « oeil », « Œil », « OEIL »… : insensible à la casse et à la ligature)
    has_eye = "oeil" in name.casefold().replace("œ", "oe")
    eye_part = "" if has_eye else f" · œil à {eye} m"
    return f"{name}{eye_part} · {sect} (az. Lambert-93) · relief {rel}"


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
    relief: str = DEFAULT_RELIEF,
    view_el_min_deg: float = DEFAULT_VIEW_EL_MIN_DEG,
    view_el_max_deg: float = DEFAULT_VIEW_EL_MAX_DEG,
    view_margin_deg: float = DEFAULT_VIEW_MARGIN_DEG,
    view_res_deg: float = DEFAULT_VIEW_RES_DEG,
) -> AnalysisResult:
    """Analyse complète ; voir la docstring du module.

    * `relief` : "sol" (défaut, MNT seul pour le rendu, les métriques et la heatmap) ou
      "sursol" (MNS). Les exclusions « sursol » de la heatmap lisent toujours le vrai MNS.
    * Vue humaine (ADR 0011) : champ vertical `view_el_min_deg` < 0 < `view_el_max_deg`
      (±60° max), marge `view_margin_deg` de part et d'autre du secteur, `view_res_deg` °/px
      sur les deux axes. Fichiers `vue_<pv>_avant/apres[/diff][_s<k>].png`, clés
      `vue_avant[_s<k>]:<pv>` etc. de `files`.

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
    relief = validate_relief(relief)
    validate_view_field(view_el_min_deg, view_el_max_deg)
    if view_margin_deg < 0 or view_res_deg <= 0:
        raise ValueError("view_margin_deg doit être >= 0 et view_res_deg > 0")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    spec = spec or PanoramaSpec()
    renderer = RayMarchRenderer()
    view_renderer = RayMarchRenderer(style=NATURAL_STYLE)
    evaluator = PanoramaImpactEvaluator()
    dems = renderer.far_dems(scene, far_dems)
    rscene = render_scene_for(scene, relief)  # scène de rendu et d'évaluation

    def report_progress(step: str, frac: float) -> None:
        if progress:
            progress(step, min(max(frac, 0.0), 1.0))

    extra = [(f"Anneau intermédiaire ({d.res:g} m)", d) for d in dems if d is not scene.far_dem]
    provenance = scene_provenance(scene, extra)
    attrib = attributions_for((p for _, p in provenance))
    vps, msgs = place_viewpoints(scene, viewpoints, dems)
    objs = [place_object(scene, o) for o in objects]
    res = AnalysisResult(out, vps, objs, params, provenance=provenance, attributions=attrib)
    res.relief = relief
    res.warnings.extend(scene.warnings)
    res.warnings.extend(msgs)
    if relief == "sol" and any("MNS" in surface_kind(d) for d in scene.mid_dems):
        res.warnings.append(
            "Relief « sol » demandé mais l'anneau intermédiaire est un MNS (sursol inclus) : "
            "réacquérir la scène avec mid_surface='dtm' (fait automatiquement par le pipeline)"
        )
    if vps:
        x0, y0 = vps[0].x, vps[0].y
        near_src = scene.dtm if relief == "sol" else scene.dsm
        res.rings.append(
            RingInfo(
                "Scène (zone proche)",
                near_src.res,
                "MNT (sol nu) ; objets posés sur le MNT"
                if relief == "sol"
                else "MNS (sursol inclus) ; objets posés sur le MNT",
                "; ".join(dict.fromkeys(f"{p.source} [{p.layer}]" for p in near_src.provenance))
                or "?",
                reach_distance(near_src.bbox, x0, y0),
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

        # Panorama 360° d'analyse (buffers, métriques)
        t0 = time.perf_counter()
        report_progress(f"panorama {vp.id}", base + 0.2 / n_steps)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            ref = renderer.render(rscene, vp, spec, far_dems=dems, with_color=False)
        for w in caught:
            msg = str(w.message)
            if msg not in res.warnings:
                res.warnings.append(msg)
        after = renderer.composite_objects(ref, rscene, vp, objs, with_color=False)
        res.timings[f"panorama:{vp.id}"] = time.perf_counter() - t0
        metrics = evaluator.evaluate(ref, after, objs, vp, params)
        res.metrics.extend(metrics)
        res.per_viewpoint[vp.id] = ViewpointResult(vp, horizon, ref, after, metrics)

        # Vues humaines (une par secteur ; sans secteur : premier objet visible, sinon sud)
        t0 = time.perf_counter()
        report_progress(f"vue {vp.id}", base + 0.5 / n_steps)
        center = first_visible_object_azimuth(after)
        frames = view_frames(
            vp,
            view_margin_deg,
            DEFAULT_VIEW_CENTER_DEG if center is None else center,
        )
        res.view_frames[vp.id] = frames
        for fr in frames:
            vspec = view_spec(fr, view_el_min_deg, view_el_max_deg, view_res_deg)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # déjà signalé par le rendu 360°
                v_ref = view_renderer.render(rscene, vp, vspec, far_dems=dems)
            v_after = view_renderer.composite_objects(v_ref, rscene, vp, objs)
            title = _view_title(vp, fr, relief)
            imgs = {
                "avant": human_view_image(v_ref, f"{title} · avant", attrib),
                "apres": human_view_image(v_after, f"{title} · après (avec objets)", attrib),
            }
            if objs:
                hl, _ = object_highlight(v_ref, v_after, len(objs))
                imgs["diff"] = human_view_image(
                    v_after,
                    f"{title} · objets surlignés",
                    attrib,
                    color=hl,
                    boxes=object_boxes(v_after, objs),
                )
            for kind, img in imgs.items():
                res.files[f"vue_{kind}{fr.suffix}:{vp.id}"] = save_png(
                    img,
                    out / f"vue_{vp.id}_{kind}{fr.suffix}.png",
                    attrib,
                    {"Relief": relief, "Title": title},
                )
        res.timings[f"vues:{vp.id}"] = time.perf_counter() - t0

        t0 = time.perf_counter()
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
        res.timings[f"buffers:{vp.id}"] = time.perf_counter() - t0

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
            rscene,
            template,
            vps,
            refs,
            params,
            step_m=heatmap_step_m,
            max_slope_pct=max_slope_pct,
            exclusion_scene=scene,  # pas d'objet sur un toit ni dans un arbre (vrai MNS)
        )
        # Score de la position initiale : objet seul, rendu exact (comme la validation)
        wsum = sum(v.weight for v in vps)
        init = 0.0
        for v, r in zip(vps, refs, strict=True):
            b = renderer.composite_objects(r, rscene, v, [template], with_color=False)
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
                buf = renderer.composite_objects(rb, rscene, v, [obj], with_color=False)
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
