"""Façade d'orchestration commune à l'UI Streamlit et à la CLI.

Aucune logique métier ici : on enchaîne `acquisition.acquire`, `export.export_all` et
`analysis.run_analysis`, avec :

* la limite de surface (défaut 500 m × 500 m, réglable) et son message explicatif ;
* la conversion WGS84 <-> Lambert-93 (pyproj) ;
* un cache de scène sur disque (`scene_cache.pkl` dans le dossier de sortie) pour relancer
  l'analyse sans retélécharger (le cache HTTP de `acquisition/` rend de toute façon le
  second `acquire` rapide) ;
* des constructeurs de points de vue / secteurs (nord vrai -> nord du quadrillage L93) ;
* des aides d'affichage cartographique (cône de secteur, heatmap en RGBA WGS84) ;
* l'injection de dépendances : `acquire_fn`, `export_fn`, `analysis_fn`, `find_360_fn`
  (par défaut les vraies fonctions, résolues à l'appel donc remplaçables par monkeypatch).

Convention : `progress(étape, fraction 0..1)` partout ; pour `generate_terrain`, les étapes
sont normalisées (`GENERATE_STEPS`) et la fraction est globale (`STEP_RANGES`).
"""

from __future__ import annotations

import hashlib
import io
import json
import pickle
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray
from pyproj import Transformer

from vueterrain.acquisition import acquire, find_nearest_360
from vueterrain.acquisition.pipeline import DEFAULT_FAR_RADIUS_M
from vueterrain.analysis import (
    AnalysisResult,
    make_sector,
    run_analysis,
    true_to_grid_azimuth,
)
from vueterrain.domain import (
    DEFAULT_CRS,
    EYE_HEIGHT_SEATED,
    Bbox,
    ImpactParams,
    Raster,
    SceneObject,
    Sector,
    Session,
    TerrainScene,
    Viewpoint,
)
from vueterrain.domain.protocols import ProgressCallback
from vueterrain.export import export_all

DEFAULT_MAX_SIDE_M = 500.0
DEFAULT_FAR_RESOLUTION_M: float | None = (
    None  # None : choix de acquire() (25 m <= 50 km, sinon 50 m)
)
CACHE_VERSION = 1
SCENE_CACHE_NAME = "scene_cache.pkl"
SESSION_NAME = "session.json"
WGS84 = "EPSG:4326"

GENERATE_STEPS = (
    "altimétrie",
    "ortho",
    "relief intermédiaire",
    "relief lointain",
    "maillage",
    "exports",
)
# (début, fin) de chaque étape dans la fraction globale de `generate_terrain`
STEP_RANGES: dict[str, tuple[float, float]] = {
    "altimétrie": (0.0, 0.35),
    "ortho": (0.35, 0.42),
    "relief intermédiaire": (0.42, 0.55),
    "relief lointain": (0.55, 0.70),
    "maillage": (0.70, 0.82),
    "exports": (0.82, 1.0),
}
# fractions internes d'acquire() -> fraction globale (acquisition = 0..0.70)
_ACQ_X = (0.0, 0.45, 0.55, 0.75, 1.0)
_ACQ_Y = (0.0, 0.35, 0.42, 0.55, 0.70)
_EXPORT_START, _EXPORT_SPAN = 0.70, 0.30


LARGE_SIDE_M = 400.0


def mesh_settings(bbox: Bbox, options: PipelineOptions) -> tuple[float, float]:
    """(near_radius, max_error) effectifs pour le maillage (ADR 0008)."""
    large = max(bbox.width, bbox.height) > LARGE_SIDE_M
    near = options.near_radius_m if options.near_radius_m is not None else (40.0 if large else 60.0)
    err = options.max_error_m if options.max_error_m is not None else (1.0 if large else 0.5)
    return near, err


def estimate_duration_s(bbox: Bbox, options: PipelineOptions | None = None) -> tuple[float, float]:
    """Durée approximative (secondes) de la génération : (à chaud, à froid).

    Mesures de l'orchestrateur : maillage 500 × 500 m = 46 s (erreur 0,5 m) ou 26 s (1,0 m) ;
    acquisition à froid ≈ 24 s sur 200 m (dont 18 s d'anneau intermédiaire), 0,5 s à chaud.
    """
    opt = options or PipelineOptions()
    _, err = mesh_settings(bbox, opt)
    k = bbox.area / 250_000.0
    mesh = max((46.0 if err < 1.0 else 26.0) * k, 2.0)
    ring = 0.0 if opt.mid_radius_m == 0 else 18.0
    cold = 6.0 + ring + 10.0 * k
    return mesh + 1.0, mesh + cold


def canopy_warnings(files: Mapping[str, Path], viewpoints: Sequence[Viewpoint]) -> list[str]:
    """Avertit si un point de vue est sous la canopée (MNS − MNT > hauteur d'œil)."""
    p = files.get("metadata.json")
    if p is None or not Path(p).is_file():
        return []
    try:
        meta = json.loads(Path(p).read_text(encoding="utf-8"))
        entries = meta.get("viewpoints", [])
    except (ValueError, OSError):
        return []
    out = []
    eye = {v.id: v.eye_height for v in viewpoints}
    for e in entries:
        above = e.get("dsm_minus_dtm_m")
        vid = e.get("id")
        if isinstance(above, int | float) and vid in eye and above > eye[vid]:
            out.append(
                f"Point de vue {vid} sous la canopée ou un bâti : MNS − MNT = {above:.1f} m, "
                f"supérieur à la hauteur d'œil ({eye[vid]:g} m) ; le panorama sera partiellement "
                "masqué, déplacez le point de vue ou relevez la hauteur d'œil."
            )
    return out


class SurfaceLimitError(ValueError):
    """Zone plus grande que la limite de surface."""


# ---------------------------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class PipelineOptions:
    max_side_m: float = DEFAULT_MAX_SIDE_M
    far_radius_m: float = DEFAULT_FAR_RADIUS_M
    far_resolution_m: float | None = DEFAULT_FAR_RESOLUTION_M
    with_ortho: bool = True
    use_scene_cache: bool = True
    # None = automatique (ADR 0008) : au-delà de 400 m de côté, max_error 1,0 m et near_radius
    # 40 m (500 m : 26 s au lieu de 46 s) ; sinon 0,5 m et 60 m.
    max_error_m: float | None = None
    near_radius_m: float | None = None
    mid_radius_m: float | None = None  # None : défaut d'acquire() (2 km) ; 0 désactive l'anneau


# ---------------------------------------------------------------------------------------------
# Coordonnées
# ---------------------------------------------------------------------------------------------
_TR: dict[tuple[str, str], Transformer] = {}


def _tr(src: str, dst: str) -> Transformer:
    key = (src, dst)
    if key not in _TR:
        _TR[key] = Transformer.from_crs(src, dst, always_xy=True)
    return _TR[key]


def point_to_l93(x: float, y: float, crs: str = DEFAULT_CRS) -> tuple[float, float]:
    """(x, y) dans `crs` -> Lambert-93. Pour EPSG:4326 : x = longitude, y = latitude."""
    if crs.upper() == DEFAULT_CRS:
        return float(x), float(y)
    xx, yy = _tr(crs, DEFAULT_CRS).transform(x, y)
    return float(xx), float(yy)


def l93_to_wgs84(x: float, y: float) -> tuple[float, float]:
    """Lambert-93 -> (latitude, longitude)."""
    lon, lat = _tr(DEFAULT_CRS, WGS84).transform(x, y)
    return float(lat), float(lon)


def bbox_to_l93(
    xmin: float, ymin: float, xmax: float, ymax: float, crs: str = DEFAULT_CRS, ndigits: int = 1
) -> Bbox:
    """Bbox saisie dans `crs` -> Bbox Lambert-93 (enveloppe des 4 coins si reprojection)."""
    if crs.upper() == DEFAULT_CRS:
        return Bbox(
            round(float(xmin), ndigits),
            round(float(ymin), ndigits),
            round(float(xmax), ndigits),
            round(float(ymax), ndigits),
            DEFAULT_CRS,
        )
    xs = [xmin, xmax, xmax, xmin]
    ys = [ymin, ymin, ymax, ymax]
    px, py = _tr(crs, DEFAULT_CRS).transform(xs, ys)
    return Bbox(
        round(float(min(px)), ndigits),
        round(float(min(py)), ndigits),
        round(float(max(px)), ndigits),
        round(float(max(py)), ndigits),
        DEFAULT_CRS,
    )


def bbox_to_wgs84(bbox: Bbox) -> tuple[float, float, float, float]:
    """(sud, ouest, nord, est) en degrés, enveloppe des 4 coins (format Leaflet)."""
    xs = [bbox.xmin, bbox.xmax, bbox.xmax, bbox.xmin]
    ys = [bbox.ymin, bbox.ymin, bbox.ymax, bbox.ymax]
    lon, lat = _tr(bbox.crs, WGS84).transform(xs, ys)
    return float(min(lat)), float(min(lon)), float(max(lat)), float(max(lon))


# ---------------------------------------------------------------------------------------------
# Limite de surface
# ---------------------------------------------------------------------------------------------
def surface_limit_message(bbox: Bbox, max_side_m: float = DEFAULT_MAX_SIDE_M) -> str | None:
    """None si la zone est acceptable, sinon un message expliquant le refus."""
    if bbox.width <= max_side_m + 1e-6 and bbox.height <= max_side_m + 1e-6:
        return None
    mpx = (bbox.width / 0.5) * (bbox.height / 0.5) / 1e6
    return (
        f"Zone de {bbox.width:.0f} × {bbox.height:.0f} m (emprise Lambert-93) : au-delà de la "
        f"limite de {max_side_m:.0f} × {max_side_m:.0f} m. Le LiDAR HD est échantillonné tous les "
        f"50 cm : cette zone représente ≈ {mpx:.1f} million de pixels par couche (MNT, MNS) "
        "sans compter l'ortho 20 cm ; le téléchargement, le temps de maillage et la mémoire "
        "croissent avec la surface. Réduisez le rectangle (un rectangle tracé sur la carte est "
        "légèrement agrandi par la reprojection) ou augmentez la limite "
        "(« côté max » dans l'application, `--max-side-m` en CLI) en connaissance de cause."
    )


def check_surface(bbox: Bbox, max_side_m: float = DEFAULT_MAX_SIDE_M) -> None:
    msg = surface_limit_message(bbox, max_side_m)
    if msg:
        raise SurfaceLimitError(msg)


def _session_bbox_l93(session: Session) -> Bbox:
    if session.bbox is None:
        raise ValueError("La session n'a pas de zone (bbox) : tracez ou fournissez un rectangle")
    b = session.bbox
    if b.crs.upper() == DEFAULT_CRS:
        return b
    return bbox_to_l93(b.xmin, b.ymin, b.xmax, b.ymax, b.crs)


# ---------------------------------------------------------------------------------------------
# Constructeurs de points de vue / objets
# ---------------------------------------------------------------------------------------------
def unique_id(base: str, existing: Iterable[str]) -> str:
    used = set(existing)
    if base not in used:
        return base
    i = 2
    while f"{base}_{i}" in used:
        i += 1
    return f"{base}_{i}"


def make_viewpoint(
    vp_id: str,
    x: float,
    y: float,
    eye_height: float = EYE_HEIGHT_SEATED,
    sector: tuple[float, float] | None = None,
    *,
    true_north: bool = False,
    label: str = "",
    weight: float = 1.0,
    params: ImpactParams | None = None,
) -> Viewpoint:
    """Point de vue (x, y) L93 avec un secteur optionnel `(az_début, az_fin)` horaire.

    Les azimuts internes sont ceux du quadrillage Lambert-93. Avec `true_north=True`, ils
    sont saisis en nord vrai et convertis au point de vue (ADR 0001, amendement).
    """
    sectors: tuple[Sector, ...] = ()
    if sector is not None:
        a0, a1 = sector
        if true_north:
            a0 = float(true_to_grid_azimuth(a0, x, y))
            a1 = float(true_to_grid_azimuth(a1, x, y))
        label_s = "nord vrai" if true_north else ""
        sectors = (make_sector(round(a0, 2), round(a1, 2), params, label_s),)
    return Viewpoint(
        vp_id, x, y, float(eye_height), sectors=sectors, weight=weight, label=label or vp_id
    )


def sector_polygon(
    x: float, y: float, az0: float, az1: float, radius_m: float, n: int = 32
) -> list[tuple[float, float]]:
    """Cône du secteur (azimuts du quadrillage L93, sens horaire) en [(lat, lon), …]."""
    span = (az1 - az0) % 360.0
    if span == 0.0 and az1 != az0:
        span = 360.0
    az = np.radians(az0 + np.linspace(0.0, span, max(n, 2)))
    px = x + radius_m * np.sin(az)
    py = y + radius_m * np.cos(az)
    lon, lat = _tr(DEFAULT_CRS, WGS84).transform(px, py)
    c_lat, c_lon = l93_to_wgs84(x, y)
    pts = [(c_lat, c_lon)] if span < 360.0 else []
    pts.extend((float(a), float(b)) for a, b in zip(lat, lon, strict=True))
    return pts


# ---------------------------------------------------------------------------------------------
# Hash de session et cache de scène
# ---------------------------------------------------------------------------------------------
def session_digest(session: Session, *extra: object) -> str:
    """Empreinte stable d'une session (hors `output_dir`) + paramètres supplémentaires."""
    d = session.to_dict()
    d.pop("output_dir", None)
    payload = json.dumps([d, [repr(e) for e in extra]], sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def scene_key(session: Session, options: PipelineOptions) -> str:
    """Clé de la scène : seuls la zone et les paramètres d'acquisition comptent."""
    bbox = _session_bbox_l93(session)
    outside = [  # un point de vue hors zone élargit l'emprise du relief lointain
        (round(v.x, 1), round(v.y, 1)) for v in session.viewpoints if not bbox.contains(v.x, v.y)
    ]
    payload = json.dumps(
        [
            CACHE_VERSION,
            bbox.cache_key(),
            outside,
            options.far_radius_m,
            options.far_resolution_m,
            options.with_ortho,
        ]
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def save_scene_cache(scene: TerrainScene, out_dir: str | Path, key: str) -> Path:
    # pickle : cache local écrit et relu par cet outil uniquement (jamais d'import externe)
    p = Path(out_dir) / SCENE_CACHE_NAME
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    with tmp.open("wb") as f:
        pickle.dump({"version": CACHE_VERSION, "key": key, "scene": scene}, f, protocol=4)
    tmp.replace(p)
    return p


def load_scene_cache(out_dir: str | Path, key: str) -> TerrainScene | None:
    p = Path(out_dir) / SCENE_CACHE_NAME
    if not p.is_file():
        return None
    try:
        with p.open("rb") as f:
            d = pickle.load(f)  # noqa: S301
        if d.get("version") == CACHE_VERSION and d.get("key") == key:
            scene = d["scene"]
            return scene if isinstance(scene, TerrainScene) else None
    except Exception:  # cache illisible ou périmé : on retélécharge
        return None
    return None


# ---------------------------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------------------------
def save_session(session: Session, path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(session.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
    return p


def load_session(path: str | Path) -> Session:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return Session.from_dict(d)
    except FileNotFoundError:
        raise
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError(f"session invalide ({path}) : {e!r}") from e


# ---------------------------------------------------------------------------------------------
# Génération du terrain
# ---------------------------------------------------------------------------------------------
@dataclass(slots=True)
class GenerationResult:
    scene: TerrainScene
    files: dict[str, Path]
    out_dir: Path
    warnings: list[str] = field(default_factory=list)
    hosts_contacted: set[str] = field(default_factory=set)
    panoramax: dict[int, Any] = field(default_factory=dict)
    from_cache: bool = False
    key: str = ""


def _emit(progress: ProgressCallback | None, frac: float) -> None:
    if progress is None:
        return
    frac = min(max(frac, 0.0), 1.0)
    name = GENERATE_STEPS[-1]
    for n, (lo, hi) in STEP_RANGES.items():
        if lo <= frac < hi:
            name = n
            break
    progress(name, frac)


def acquire_scene_for(
    session: Session,
    out_dir: str | Path,
    progress: ProgressCallback | None = None,
    *,
    options: PipelineOptions | None = None,
    acquire_fn: Callable[..., Any] | None = None,
    with_panoramax: bool = False,
) -> tuple[Any, bool, str]:
    """Scène de la session : cache disque s'il correspond, sinon `acquire`.

    Retourne (AcquisitionResult | TerrainScene, from_cache, clé).
    """
    opt = options or PipelineOptions()
    bbox = _session_bbox_l93(session)
    check_surface(bbox, opt.max_side_m)
    key = scene_key(session, opt)
    if opt.use_scene_cache and not with_panoramax:
        cached = load_scene_cache(out_dir, key)
        if cached is not None:
            return cached, True, key
    fn = acquire_fn or acquire

    def cb(_step: str, f: float) -> None:
        _emit(progress, float(np.interp(f, _ACQ_X, _ACQ_Y)))

    kwargs: dict[str, Any] = {"with_ortho": opt.with_ortho}
    if opt.far_resolution_m is not None:
        kwargs["far_resolution"] = opt.far_resolution_m
    if opt.mid_radius_m is not None:
        kwargs["mid_radius_m"] = opt.mid_radius_m
    if with_panoramax:
        kwargs["with_panoramax"] = True
    acq = fn(
        bbox,
        [(v.x, v.y) for v in session.viewpoints],
        opt.far_radius_m,
        cb,
        **kwargs,
    )
    return acq, False, key


def generate_terrain(
    session: Session,
    out_dir: str | Path | None = None,
    progress: ProgressCallback | None = None,
    *,
    options: PipelineOptions | None = None,
    acquire_fn: Callable[..., Any] | None = None,
    export_fn: Callable[..., dict[str, Path]] | None = None,
    scene: TerrainScene | None = None,
    with_panoramax: bool = False,
) -> GenerationResult:
    """Acquisition (ou cache) + exports (GLB, OBJ, GeoTIFF, script Blender, métadonnées).

    Lève `SurfaceLimitError` au-delà de la limite de surface, avant tout accès réseau.
    `scene` : scène déjà en mémoire (évite l'acquisition). Écrit aussi `session.json`.
    """
    opt = options or PipelineOptions()
    out = Path(out_dir if out_dir is not None else session.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []
    hosts: set[str] = set()
    pano: dict[int, Any] = {}
    if scene is not None:
        check_surface(_session_bbox_l93(session), opt.max_side_m)
        from_cache, key = True, scene_key(session, opt)
        _emit(progress, STEP_RANGES["relief lointain"][1])
    else:
        _emit(progress, 0.0)
        got, from_cache, key = acquire_scene_for(
            session,
            out,
            progress,
            options=opt,
            acquire_fn=acquire_fn,
            with_panoramax=with_panoramax,
        )
        if isinstance(got, TerrainScene):
            scene = got
            _emit(progress, STEP_RANGES["relief lointain"][1])
        else:
            scene = got.scene
            warnings.extend(got.warnings)
            hosts = set(got.hosts_contacted)
            pano = dict(got.panoramax)
            if opt.use_scene_cache:
                save_scene_cache(scene, out, key)
    for w in scene.warnings:
        if w not in warnings:
            warnings.append(w)

    def cb(_step: str, f: float) -> None:
        _emit(progress, _EXPORT_START + _EXPORT_SPAN * f)

    fn = export_fn or export_all
    near, err = mesh_settings(_session_bbox_l93(session), opt)
    files = fn(
        scene, out, session.viewpoints, session.objects, cb, near_radius=near, max_error=err
    )
    for w in canopy_warnings(files, session.viewpoints):
        if w not in warnings:
            warnings.append(w)
    save_session(session, out / SESSION_NAME)
    _emit(progress, 1.0)
    return GenerationResult(scene, files, out, warnings, hosts, pano, from_cache, key)


# ---------------------------------------------------------------------------------------------
# Analyse
# ---------------------------------------------------------------------------------------------
def analyze(
    session: Session,
    scene: TerrainScene | None = None,
    out_dir: str | Path | None = None,
    progress: ProgressCallback | None = None,
    *,
    heatmap_for: str | SceneObject | None = None,
    params: ImpactParams | None = None,
    with_panoramax: bool = False,
    panoramax: Mapping[str, Any] | None = None,
    panoramax_radius_m: float = 10_000.0,
    options: PipelineOptions | None = None,
    acquire_fn: Callable[..., Any] | None = None,
    analysis_fn: Callable[..., AnalysisResult] | None = None,
    find_360_fn: Callable[..., Any] | None = None,
    **kwargs: Any,
) -> AnalysisResult:
    """Analyse d'impact (`run_analysis`) sur la session ; `kwargs` est transmis tel quel.

    Sans `scene`, la scène est relue du cache disque de `out_dir` ou réacquise.
    `with_panoramax` cherche la photo 360° la plus proche de chaque point de vue (réseau).
    """
    opt = options or PipelineOptions()
    out = Path(out_dir if out_dir is not None else session.output_dir)
    if not session.viewpoints:
        raise ValueError(
            "Aucun point de vue : l'analyse d'impact nécessite au moins un point de vue"
        )
    if isinstance(heatmap_for, str) and heatmap_for not in {o.id for o in session.objects}:
        raise ValueError(
            f"Objet « {heatmap_for} » inconnu pour la carte de chaleur ; "
            f"objets de la session : {[o.id for o in session.objects]}"
        )
    pano: dict[str, Any] | None = dict(panoramax) if panoramax is not None else None
    if scene is None:
        got, _, key = acquire_scene_for(
            session,
            out,
            progress,
            options=opt,
            acquire_fn=acquire_fn,
            with_panoramax=with_panoramax,
        )
        if isinstance(got, TerrainScene):
            scene = got
        else:
            scene = got.scene
            if opt.use_scene_cache:
                save_scene_cache(scene, out, key)
    if with_panoramax and pano is None:
        finder = find_360_fn or find_nearest_360
        pano = {}
        for v in session.viewpoints:
            try:
                pano[v.id] = finder(v.x, v.y, panoramax_radius_m)
            except Exception as e:  # réseau absent : cas normal (pas de contrôle)
                scene_warn = f"Panoramax : recherche impossible pour {v.id} : {e}"
                scene = _with_warning(scene, scene_warn)
                pano[v.id] = None
    fn = analysis_fn or run_analysis
    res = fn(
        scene,
        session.viewpoints,
        session.objects,
        out,
        params or ImpactParams(),
        heatmap_for,
        pano,
        progress,
        **kwargs,
    )
    save_session(session, out / SESSION_NAME)
    return res


def _with_warning(scene: TerrainScene, msg: str) -> TerrainScene:
    from dataclasses import replace

    return replace(scene, warnings=(*scene.warnings, msg))


def run_all(
    session: Session,
    out_dir: str | Path | None = None,
    progress: ProgressCallback | None = None,
    *,
    heatmap_for: str | SceneObject | None = None,
    params: ImpactParams | None = None,
    with_panoramax: bool = False,
    options: PipelineOptions | None = None,
    acquire_fn: Callable[..., Any] | None = None,
    export_fn: Callable[..., dict[str, Path]] | None = None,
    analysis_fn: Callable[..., AnalysisResult] | None = None,
    find_360_fn: Callable[..., Any] | None = None,
    **kwargs: Any,
) -> tuple[GenerationResult, AnalysisResult]:
    """Génère le terrain puis analyse (la scène reste en mémoire entre les deux étapes)."""
    gen = generate_terrain(
        session,
        out_dir,
        progress,
        options=options,
        acquire_fn=acquire_fn,
        export_fn=export_fn,
    )
    ana = analyze(
        session,
        gen.scene,
        gen.out_dir,
        progress,
        heatmap_for=heatmap_for,
        params=params,
        with_panoramax=with_panoramax,
        options=options,
        analysis_fn=analysis_fn,
        find_360_fn=find_360_fn,
        **kwargs,
    )
    return gen, ana


# ---------------------------------------------------------------------------------------------
# Archives de téléchargement
# ---------------------------------------------------------------------------------------------
OBJ_BUNDLE = ("terrain.obj", "terrain.mtl", "terrain.jpg")
GEOTIFF_BUNDLE = ("mnt.tif", "mns.tif", "ortho.tif")


def zip_files(files: Mapping[str, Path], names: Iterable[str]) -> bytes:
    """Zip en mémoire des fichiers `names` présents dans `files` (ignore les absents)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n in names:
            p = files.get(n)
            if p is not None and Path(p).is_file():
                z.write(p, arcname=n)
    return buf.getvalue()


# ---------------------------------------------------------------------------------------------
# Heatmap -> calque cartographique
# ---------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class HeatmapOverlay:
    rgba: NDArray[np.uint8]  # (H, W, 4), ligne 0 = nord
    bounds: tuple[float, float, float, float]  # (sud, ouest, nord, est) degrés
    vmin: float
    vmax: float


def heatmap_overlay_wgs84(raster: Raster, max_px: int = 512) -> HeatmapOverlay:
    """Heatmap (grille L93, NaN = exclu) rééchantillonnée sur une grille lat/lon alignée.

    Vert = score bas (peu gênant), rouge = score haut ; NaN transparent. Échelle relative
    min..max des positions valides (bornes dans `vmin`/`vmax`).
    """
    south, west, north, east = bbox_to_wgs84(raster.bbox)
    rows, cols = raster.shape
    h = int(min(max(rows, 2), max_px))
    w = int(min(max(cols, 2), max_px))
    lons = west + (np.arange(w) + 0.5) / w * (east - west)
    lats = north - (np.arange(h) + 0.5) / h * (north - south)
    LON, LAT = np.meshgrid(lons, lats)
    X, Y = _tr(WGS84, raster.crs).transform(LON, LAT)
    r, c = raster.transform.xy_to_rc(X, Y)
    ri = np.round(r).astype(int)
    ci = np.round(c).astype(int)
    ok = (ri >= 0) & (ri < rows) & (ci >= 0) & (ci < cols)
    vals = np.full((h, w), np.nan)
    vals[ok] = raster.data[ri[ok], ci[ok]]
    valid = np.isfinite(vals)
    vmin = float(np.nanmin(vals)) if valid.any() else 0.0
    vmax = float(np.nanmax(vals)) if valid.any() else 1.0
    t = np.where(valid, (vals - vmin) / max(vmax - vmin, 1e-9), 0.0)
    rgba = np.zeros((h, w, 4), np.uint8)
    rgba[..., 0] = np.clip(2.0 * t, 0, 1) * 255  # vert -> jaune -> rouge
    rgba[..., 1] = np.clip(2.0 - 2.0 * t, 0, 1) * 200
    rgba[..., 2] = 40
    rgba[..., 3] = np.where(valid, 255, 0)
    return HeatmapOverlay(rgba, (south, west, north, east), vmin, vmax)


def metrics_rows(res: AnalysisResult) -> list[dict[str, Any]]:
    """Lignes du tableau de métriques (une par objet et point de vue)."""
    rows: list[dict[str, Any]] = []
    for m in res.metrics:
        rows.append(
            {
                "objet": m.object_id,
                "point de vue": m.viewpoint_id,
                "visible": "oui" if m.visible else "non",
                "angle solide (sr)": round(m.solid_angle_sr, 5),
                "Δ azimut (°)": round(m.az_extent_deg, 2),
                "Δ élévation (°)": round(m.el_extent_deg, 2),
                "paysage masqué (%)": round(100 * m.landscape_masked_frac, 1),
                "horizon masqué (%)": round(100 * m.horizon_masked_frac, 1),
                "poids secteur": round(m.sector_weight_mean, 2),
                "score (0-100)": round(m.score, 1),
            }
        )
    return rows


def session_summary(session: Session) -> str:
    """Résumé d'une ligne de la session (CLI `session show`, UI)."""
    b = session.bbox
    zone = "aucune zone" if b is None else f"{b.width:.0f} × {b.height:.0f} m"
    return f"{zone} ; {len(session.viewpoints)} point(s) de vue ; {len(session.objects)} objet(s)"


__all__ = [
    "DEFAULT_MAX_SIDE_M",
    "GENERATE_STEPS",
    "STEP_RANGES",
    "GenerationResult",
    "HeatmapOverlay",
    "PipelineOptions",
    "SurfaceLimitError",
    "acquire_scene_for",
    "analyze",
    "bbox_to_l93",
    "bbox_to_wgs84",
    "canopy_warnings",
    "check_surface",
    "estimate_duration_s",
    "mesh_settings",
    "generate_terrain",
    "heatmap_overlay_wgs84",
    "l93_to_wgs84",
    "load_scene_cache",
    "load_session",
    "make_viewpoint",
    "metrics_rows",
    "point_to_l93",
    "run_all",
    "save_scene_cache",
    "save_session",
    "scene_key",
    "sector_polygon",
    "session_digest",
    "session_summary",
    "surface_limit_message",
    "unique_id",
    "zip_files",
]
