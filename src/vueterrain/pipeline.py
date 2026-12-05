"""Façade d'orchestration commune à l'UI Streamlit et à la CLI.

Aucune logique métier ici : on enchaîne `acquisition.acquire`, `export.export_all` et
`analysis.run_analysis`, avec :

* la limite de surface (défaut 500 m × 500 m, réglable) et son message explicatif ;
* la conversion WGS84 <-> Lambert-93 (pyproj) ;
* un cache de scène sur disque (`scene_cache.npz`, sans pickle, ADR 0010, dans le dossier de
  sortie) pour relancer l'analyse sans retélécharger (le cache HTTP de `acquisition/` rend de
  toute façon le second `acquire` rapide) ;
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
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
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
    CandidatePosition,
    GeoTransform,
    ImpactParams,
    LocalFrame,
    Provenance,
    Raster,
    SceneObject,
    Sector,
    Session,
    TerrainScene,
    Viewpoint,
)
from vueterrain.domain.protocols import ProgressCallback
from vueterrain.export import export_all
from vueterrain.export.metadata import attributions, collect_provenance
from vueterrain.viewshed.view import (
    DEFAULT_RELIEF,
    DEFAULT_VIEW_EL_MAX_DEG,
    DEFAULT_VIEW_EL_MIN_DEG,
    DEFAULT_VIEW_MARGIN_DEG,
    validate_relief,
    validate_view_field,
)

DEFAULT_MAX_SIDE_M = 500.0
DEFAULT_FAR_RESOLUTION_M: float | None = (
    None  # None : choix de acquire() (25 m <= 50 km, sinon 50 m)
)
CACHE_VERSION = 3
SCENE_CACHE_NAME = "scene_cache.npz"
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

    Mesures (gate 5) pour 200 × 200 m : ≈ 3 s à chaud, ≈ 66 s à froid (dont ≈ 54 s d'anneau
    intermédiaire de 2 km) ; maillage 500 × 500 m = 46 s (erreur 0,5 m) ou 26 s (1,0 m).
    """
    opt = options or PipelineOptions()
    _, err = mesh_settings(bbox, opt)
    k = bbox.area / 250_000.0
    mesh = max((46.0 if err < 1.0 else 26.0) * k**1.6, 2.0)
    ring = 0.0 if opt.mid_radius_m == 0 else 54.0
    cold = 8.0 + ring + 10.0 * k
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


def annotate_metadata(
    files: Mapping[str, Path],
    relief: str,
    generation: bool = False,
    scene: TerrainScene | None = None,
) -> None:
    """Consigne le mode de relief dans `metadata.json` (s'il existe).

    `relief` = relief de la dernière analyse (ou de la génération tant qu'aucune analyse n'a
    eu lieu) ; `generation` vrai : consigne aussi `relief_generation` (options au moment de
    l'export, l'analyse pouvant ensuite être relancée avec un autre relief).
    `scene` (analyse) : scène effectivement analysée (ex. réacquise par `analyze --relief`) ;
    `provenance`, `attributions` et `licenses` sont alors mis à jour, la provenance de la
    génération étant conservée dans `provenance_generation` si elle diffère.
    """
    p = files.get("metadata.json")
    if p is None or not Path(p).is_file():
        return
    try:
        meta = json.loads(Path(p).read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return
    if not isinstance(meta, dict):
        return
    meta["relief"] = relief
    if generation or "relief_generation" not in meta:
        meta["relief_generation"] = relief
    meta["relief_note"] = (
        "analyse (vues, métriques, heatmap) sur le MNT seul ; exclusion sursol sur le MNS ; "
        "maillage exporté inchangé"
        if relief == "sol"
        else "analyse sur le MNS (arbres et bâti inclus)"
    )
    if scene is not None:
        _update_provenance(meta, scene)
    Path(p).write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")


def _update_provenance(meta: dict[str, Any], scene: TerrainScene) -> None:
    """Provenance / attributions / licences de `meta` = celles de `scene` (analyse)."""
    prov = collect_provenance(scene)
    new = json.loads(json.dumps([asdict(p) for p in prov], ensure_ascii=False))
    old = meta.get("provenance")
    if old == new:
        return
    if "provenance_generation" not in meta and old is not None:
        meta["provenance_generation"] = old
    meta["provenance"] = new
    meta["attributions"] = attributions(prov)
    meta["licenses"] = sorted({p.license for p in prov if p.license})
    meta["provenance_note"] = "provenance de la scène de la dernière analyse"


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
    mid_resolution_m: float | None = None  # None : défaut d'acquire()
    mid_surface: str | None = None  # None : défaut d'acquire() ("dsm")
    resolution_m: float | None = None  # résolution MNT/MNS ; None : native IGN
    ortho_resolution_m: float | None = None  # None : native IGN
    with_mid_ortho: bool = True  # ortho basse résolution de l'anneau intermédiaire (ADR 0012)
    mid_ortho_resolution_m: float | None = None  # None : défaut d'acquire() (2 m)
    # Relief (ADR 0011) : "sol" (défaut) = rendu, métriques et heatmap sur le MNT seul, anneau
    # intermédiaire en MNT ; "sursol" = MNS (arbres, bâti). Exclusion sursol de la heatmap :
    # toujours sur le vrai MNS.
    relief: str = DEFAULT_RELIEF
    # Vue humaine (ADR 0011) : champ vertical (min < 0 < max, ±60°) et marge autour du secteur
    view_el_min_deg: float = DEFAULT_VIEW_EL_MIN_DEG
    view_el_max_deg: float = DEFAULT_VIEW_EL_MAX_DEG
    view_margin_deg: float = DEFAULT_VIEW_MARGIN_DEG

    def __post_init__(self) -> None:
        """Valide le relief (normalisé en minuscules) et le champ vertical de la vue."""
        object.__setattr__(self, "relief", validate_relief(self.relief))
        validate_view_field(self.view_el_min_deg, self.view_el_max_deg)
        if self.view_margin_deg < 0:
            raise ValueError("view_margin_deg doit être >= 0")

    @property
    def effective_mid_surface(self) -> str | None:
        """Surface de l'anneau intermédiaire : explicite, sinon "dtm" en relief « sol »,
        sinon None (défaut d'`acquire()`, MNS)."""
        if self.mid_surface is not None:
            return self.mid_surface
        return "dtm" if self.relief == "sol" else None

    def for_generation(self) -> PipelineOptions:
        """Options sans les paramètres de vue (analyse seule) : base de la clé de génération."""
        return replace(
            self,
            view_el_min_deg=DEFAULT_VIEW_EL_MIN_DEG,
            view_el_max_deg=DEFAULT_VIEW_EL_MAX_DEG,
            view_margin_deg=DEFAULT_VIEW_MARGIN_DEG,
        )

    def analysis_kwargs(self) -> dict[str, Any]:
        """Arguments de `run_analysis` portés par les options (relief, vue humaine)."""
        return {
            "relief": self.relief,
            "view_el_min_deg": self.view_el_min_deg,
            "view_el_max_deg": self.view_el_max_deg,
            "view_margin_deg": self.view_margin_deg,
        }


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
            options.mid_radius_m,
            options.mid_resolution_m,
            options.effective_mid_surface,
            options.resolution_m,
            options.ortho_resolution_m,
            options.with_mid_ortho,
            options.mid_ortho_resolution_m,
        ]
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _raster_meta(r: Raster) -> dict[str, Any]:
    t = r.transform
    return {
        "x0": t.x0,
        "y0": t.y0,
        "res": t.res,
        "crs": r.crs,
        "provenance": [asdict(p) for p in r.provenance],
    }


def _raster_from(meta: Mapping[str, Any], data: NDArray[np.generic]) -> Raster:
    provs = tuple(
        Provenance(**{**p, "notes": tuple(p.get("notes", ()))}) for p in meta["provenance"]
    )
    t = GeoTransform(float(meta["x0"]), float(meta["y0"]), float(meta["res"]))
    return Raster(data, t, str(meta["crs"]), provs)


def save_scene_cache(scene: TerrainScene, out_dir: str | Path, key: str) -> Path:
    """Écrit la scène en `.npz` (tableaux) + métadonnées JSON embarquées, sans pickle (ADR 0010)."""
    p = Path(out_dir) / SCENE_CACHE_NAME
    p.parent.mkdir(parents=True, exist_ok=True)
    arrays: dict[str, NDArray[np.generic]] = {"dtm": scene.dtm.data, "dsm": scene.dsm.data}
    meta: dict[str, Any] = {
        "version": CACHE_VERSION,
        "key": key,
        "bbox": asdict(scene.bbox),
        "frame": asdict(scene.frame),
        "dtm": _raster_meta(scene.dtm),
        "dsm": _raster_meta(scene.dsm),
        "far_dem": None,
        "ortho": None,
        "mid_dems": [],
        "mid_ortho": None,
        "warnings": list(scene.warnings),
    }
    if scene.far_dem is not None:
        arrays["far_dem"] = scene.far_dem.data
        meta["far_dem"] = _raster_meta(scene.far_dem)
    if scene.ortho is not None:
        arrays["ortho"] = scene.ortho.data
        meta["ortho"] = _raster_meta(scene.ortho)
    if scene.mid_ortho is not None:
        arrays["mid_ortho"] = scene.mid_ortho.data
        meta["mid_ortho"] = _raster_meta(scene.mid_ortho)
    for i, m in enumerate(scene.mid_dems):
        arrays[f"mid_{i}"] = m.data
        meta["mid_dems"].append(_raster_meta(m))
    blob = np.frombuffer(json.dumps(meta, ensure_ascii=False).encode("utf-8"), dtype=np.uint8)
    tmp = p.with_name(p.name + ".tmp")
    with tmp.open("wb") as f:
        np.savez(f, **{**arrays, "meta": blob})  # type: ignore[arg-type]
    tmp.replace(p)
    return p


def load_scene_cache(out_dir: str | Path, key: str) -> TerrainScene | None:
    """Relit la scène du cache `.npz` ; None si absent, périmé, invalide ou d'une autre clé.

    Jamais de désérialisation d'objets (`allow_pickle=False`) : un fichier piégé n'est pas exécuté.
    """
    p = Path(out_dir) / SCENE_CACHE_NAME
    if not p.is_file():
        return None
    try:
        with np.load(p, allow_pickle=False) as z:
            meta = json.loads(bytes(z["meta"]).decode("utf-8"))
            if meta.get("version") != CACHE_VERSION or meta.get("key") != key:
                return None

            def raster(name: str, m: Mapping[str, Any] | None) -> Raster | None:
                return None if m is None else _raster_from(m, z[name])

            dtm = raster("dtm", meta["dtm"])
            dsm = raster("dsm", meta["dsm"])
            assert dtm is not None and dsm is not None
            mids = tuple(_raster_from(m, z[f"mid_{i}"]) for i, m in enumerate(meta["mid_dems"]))
            return TerrainScene(
                Bbox(**meta["bbox"]),
                dtm,
                dsm,
                LocalFrame(**meta["frame"]),
                far_dem=raster("far_dem", meta["far_dem"]),
                ortho=raster("ortho", meta["ortho"]),
                mid_dems=mids,
                mid_ortho=raster("mid_ortho", meta.get("mid_ortho")),
                warnings=tuple(meta["warnings"]),
            )
    except Exception:  # cache illisible, périmé ou piégé (pickle refusé) : on retélécharge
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

    kwargs: dict[str, Any] = {
        "with_ortho": opt.with_ortho,
        "with_mid_ortho": opt.with_mid_ortho,
    }
    if opt.far_resolution_m is not None:
        kwargs["far_resolution"] = opt.far_resolution_m
    if opt.mid_radius_m is not None:
        kwargs["mid_radius_m"] = opt.mid_radius_m
    for name, val in (
        ("mid_resolution", opt.mid_resolution_m),
        ("mid_surface", opt.effective_mid_surface),
        ("resolution", opt.resolution_m),
        ("ortho_resolution", opt.ortho_resolution_m),
        ("mid_ortho_resolution", opt.mid_ortho_resolution_m),
    ):
        if val is not None:
            kwargs[name] = val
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
    check_surface(_session_bbox_l93(session), opt.max_side_m)  # avant tout effet de bord
    out = Path(out_dir if out_dir is not None else session.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []
    hosts: set[str] = set()
    pano: dict[int, Any] = {}
    if scene is not None:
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
    export_kw: dict[str, Any] = {"near_radius": near, "max_error": err}
    if not session.viewpoints:
        # sans point de vue : le centre de la bbox sert de zone pleine résolution (maillage)
        b = _session_bbox_l93(session)
        export_kw["full_resolution_xy"] = [((b.xmin + b.xmax) / 2, (b.ymin + b.ymax) / 2)]
    files = fn(scene, out, session.viewpoints, session.objects, cb, **export_kw)
    annotate_metadata(files, opt.relief, generation=True)
    if opt.relief == "sursol":  # en relief « sol », arbres et bâti sont ignorés au rendu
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

    Relief et vue humaine viennent de `options` (`PipelineOptions.analysis_kwargs()`) ; un
    argument explicite de `kwargs` (ex. `relief="sursol"`) l'emporte.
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
            f"Aucun objet d'identifiant « {heatmap_for} » pour la carte de chaleur ; "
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
    akw = {**opt.analysis_kwargs(), **kwargs}  # un argument explicite l'emporte
    res = fn(
        scene,
        session.viewpoints,
        session.objects,
        out,
        params or ImpactParams(),
        heatmap_for,
        pano,
        progress,
        **akw,
    )
    annotate_metadata(
        {"metadata.json": out / "metadata.json"},
        validate_relief(akw.get("relief", opt.relief)),
        scene=scene,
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


ZIP_EXCLUDED_NAMES = (SCENE_CACHE_NAME, "scene_cache.pkl")
ZIP_EXCLUDED_DIRS = ("uploads",)


def produced_paths(gen: GenerationResult | None, ana: AnalysisResult | None) -> set[Path]:
    """Fichiers produits par le dernier passage (generate + analyze) : à zipper seuls.

    Le dossier de sortie est partagé : il peut contenir des fichiers d'analyses précédentes.
    """
    out: set[Path] = set()
    if gen is not None:
        out.update(Path(p) for p in gen.files.values())
        out.add(Path(gen.out_dir) / SESSION_NAME)
    if ana is not None:
        out.update(Path(p) for p in ana.files.values())
        if ana.report is not None:
            out.add(Path(ana.report))
    return out


def zip_output_dir(out_dir: str | Path, only: Iterable[str | Path] | None = None) -> bytes:
    """Zip en mémoire du dossier de sortie, sans le cache de scène, les uploads ni les `.tmp`.

    `only` : si fourni, seuls ces fichiers (existants, sous `out_dir`) sont archivés.
    """
    root = Path(out_dir)
    keep = None if only is None else {Path(p).resolve() for p in only}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(root.rglob("*")):
            rel = p.relative_to(root)
            if (
                not p.is_file()
                or p.name in ZIP_EXCLUDED_NAMES
                or p.suffix == ".tmp"
                or rel.parts[0] in ZIP_EXCLUDED_DIRS
                or (keep is not None and p.resolve() not in keep)
            ):
                continue
            z.write(p, arcname=rel.as_posix())
    return buf.getvalue()


# ---------------------------------------------------------------------------------------------
# Heatmap : recommandation (meilleure position dans le secteur d'intérêt)
# ---------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class HeatmapRecommendation:
    """`overall` : meilleure position globale (best[0]) ; `sector` : meilleure DANS un secteur.

    `HeatmapResult.best` = top N, puis (N+1-ième) la meilleure position `in_sector` si aucune
    du top N n'y est : la première position `in_sector` de la liste est donc la meilleure du
    secteur.
    """

    overall: CandidatePosition | None
    sector: CandidatePosition | None

    @property
    def overall_out_of_sector(self) -> bool:
        return self.overall is not None and self.overall.in_sector is False


@dataclass(frozen=True, slots=True)
class HeatmapMarker:
    rank: int  # rang dans `best` (1 = meilleure globale)
    candidate: CandidatePosition
    is_sector_best: bool
    label: str


def candidate_score(c: CandidatePosition) -> float:
    return c.validated_score if c.validated_score is not None else c.score


def heatmap_recommendation(best: Sequence[CandidatePosition]) -> HeatmapRecommendation:
    return HeatmapRecommendation(
        best[0] if best else None, next((c for c in best if c.in_sector), None)
    )


def heatmap_summary(best: Sequence[CandidatePosition], initial: float | None) -> str:
    """Synthèse : meilleure position du secteur d'abord, puis la globale si hors secteur."""
    rec = heatmap_recommendation(best)
    if rec.overall is None:
        return ""
    init = "" if initial is None else f"position initiale {initial:.1f}, "
    parts = []
    if rec.sector is not None:
        c = rec.sector
        parts.append(
            f"meilleure position dans le secteur d'intérêt ({c.x:.0f}, {c.y:.0f}) : "
            f"{candidate_score(c):.1f}"
        )
        if rec.overall is not rec.sector and rec.overall.in_sector is not True:
            o = rec.overall
            parts.append(
                f"meilleure position globale ({o.x:.0f}, {o.y:.0f}) : {candidate_score(o):.1f} "
                "(hors secteur)"
            )
    else:
        o = rec.overall
        flag = " (hors secteur)" if rec.overall_out_of_sector else ""
        parts.append(
            f"meilleure position globale ({o.x:.0f}, {o.y:.0f}) : {candidate_score(o):.1f}"
            f"{flag} ; aucune position validée dans le secteur d'intérêt"
        )
    return init + " ; ".join(parts) + ". Plus bas = moins gênant."


def heatmap_markers(best: Sequence[CandidatePosition], limit: int = 5) -> list[HeatmapMarker]:
    """Marqueurs de carte sans doublon : top `limit` + la meilleure du secteur (distincte)."""
    rec = heatmap_recommendation(best)
    out: list[HeatmapMarker] = []
    for rank, c in enumerate(best, 1):
        is_best_sector = c is rec.sector
        if rank > limit and not is_best_sector:
            continue
        sc = candidate_score(c)
        if is_best_sector:
            label = f"Meilleure dans le secteur (#{rank}) : score {sc:.1f} (plus bas = mieux)"
        else:
            tail = " – hors secteur" if c.in_sector is False else ""
            label = f"#{rank} : score {sc:.1f}{tail} (plus bas = mieux)"
        out.append(HeatmapMarker(rank, c, is_best_sector, label))
    return out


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
    "annotate_metadata",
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
    "produced_paths",
    "zip_files",
    "zip_output_dir",
    "heatmap_markers",
    "heatmap_recommendation",
    "heatmap_summary",
]
