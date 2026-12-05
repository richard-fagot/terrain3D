"""Vue humaine d'un secteur et mode de relief (ADR 0011).

* **Cadrage** (`view_frames`) : une vue par secteur d'intérêt, de `az_start − marge` à
  `az_end + marge` (passage par le nord géré) ; sans secteur, 90° centrés sur l'azimut du
  premier objet visible, sinon plein sud.
* **Grille** (`view_spec`) : projection cylindrique équidistante, même pas angulaire sur les deux
  axes (horizon droit, verticales verticales), champ vertical paramétrable (défaut −20°…+25°).
  `PanoramaSpec.az_start_deg/az_span_deg` sont respectés par `RayMarchRenderer` : seules les
  colonnes utiles sont rendues.
* **Relief** (`render_scene_for`) : `"sol"` (défaut) = rendu et métriques sur le MNT seul (scène
  dérivée où MNS := MNT) ; `"sursol"` = MNS (arbres et bâti). Les exclusions « sursol » de la
  heatmap utilisent toujours la scène réelle.
"""

from __future__ import annotations

import math
import warnings
from dataclasses import dataclass, replace

import numpy as np
from scipy import ndimage

from vueterrain.domain import (
    ABOVE_GROUND_THRESHOLD_M,
    PanoramaBuffers,
    PanoramaSpec,
    Raster,
    Sector,
    SurfaceClass,
    TerrainScene,
)
from vueterrain.domain.viewpoint import Viewpoint
from vueterrain.horizon import GridSampler

DEFAULT_VIEW_EL_MIN_DEG = -20.0
DEFAULT_VIEW_EL_MAX_DEG = 25.0
DEFAULT_VIEW_RES_DEG = 0.045  # ≈ 2000 px pour 90°
DEFAULT_VIEW_MARGIN_DEG = 5.0
DEFAULT_VIEW_FOV_DEG = 90.0  # point de vue sans secteur
DEFAULT_VIEW_CENTER_DEG = 180.0  # plein sud (comme import_blender.py)
VIEW_EL_LIMIT_DEG = 60.0
RELIEF_MODES = ("sol", "sursol")
DEFAULT_RELIEF = "sol"


@dataclass(frozen=True, slots=True)
class ViewFrame:
    """Cadrage horizontal d'une vue : arc horaire de `az_start_deg` sur `az_span_deg`."""

    az_start_deg: float
    az_span_deg: float
    sector: Sector | None = None
    suffix: str = ""  # "" pour le premier secteur, "_s2", "_s3"… ensuite

    @property
    def center_deg(self) -> float:
        """Azimut du centre du cadrage, dans [0, 360)."""
        return float(np.mod(self.az_start_deg + self.az_span_deg / 2.0, 360.0))


def validate_view_field(el_min_deg: float, el_max_deg: float) -> None:
    """Champ vertical : min < 0 < max, bornes dans ±60° ; ValueError sinon."""
    if not (el_min_deg < 0.0 < el_max_deg):
        raise ValueError(
            f"champ vertical invalide ({el_min_deg:g}° … {el_max_deg:g}°) : il faut "
            "view_el_min_deg < 0 < view_el_max_deg (l'horizon doit être dans l'image)"
        )
    if el_min_deg < -VIEW_EL_LIMIT_DEG or el_max_deg > VIEW_EL_LIMIT_DEG:
        raise ValueError(
            f"champ vertical invalide ({el_min_deg:g}° … {el_max_deg:g}°) : bornes limitées à "
            f"±{VIEW_EL_LIMIT_DEG:g}°"
        )


def validate_relief(relief: str) -> str:
    """Normalise le mode de relief (« sol » ou « sursol ») ; ValueError sinon."""
    r = str(relief).strip().lower()
    if r not in RELIEF_MODES:
        raise ValueError(f"relief doit valoir {' ou '.join(RELIEF_MODES)} (reçu « {relief} »)")
    return r


def _sector_span(s: Sector) -> float:
    span = float(np.mod(s.az_end - s.az_start, 360.0))
    if span == 0.0 and s.az_end != s.az_start:
        span = 360.0
    return span


def view_frames(
    viewpoint: Viewpoint,
    margin_deg: float = DEFAULT_VIEW_MARGIN_DEG,
    default_center_deg: float = DEFAULT_VIEW_CENTER_DEG,
    default_fov_deg: float = DEFAULT_VIEW_FOV_DEG,
) -> list[ViewFrame]:
    """Cadrages d'un point de vue : un par secteur (marge de chaque côté, total ≤ 360°) ;
    sans secteur, `default_fov_deg` centrés sur `default_center_deg`."""
    if margin_deg < 0:
        raise ValueError("margin_deg doit être >= 0")
    if not viewpoint.sectors:
        fov = min(max(default_fov_deg, 1.0), 360.0)
        start = float(np.mod(default_center_deg - fov / 2.0, 360.0))
        return [ViewFrame(start, fov)]
    out = []
    for i, s in enumerate(viewpoint.sectors):
        span = min(_sector_span(s) + 2.0 * margin_deg, 360.0)
        start = s.az_start - margin_deg if span < 360.0 else s.az_start
        out.append(ViewFrame(float(np.mod(start, 360.0)), span, s, f"_s{i + 1}" if i else ""))
    return out


def view_spec(
    frame: ViewFrame,
    el_min_deg: float = DEFAULT_VIEW_EL_MIN_DEG,
    el_max_deg: float = DEFAULT_VIEW_EL_MAX_DEG,
    res_deg: float = DEFAULT_VIEW_RES_DEG,
) -> PanoramaSpec:
    """Grille équidistante (même pas sur les deux axes) couvrant le cadrage et le champ."""
    validate_view_field(el_min_deg, el_max_deg)
    if res_deg <= 0:
        raise ValueError("res_deg doit être > 0")
    return PanoramaSpec(
        az_res_deg=res_deg,
        el_res_deg=res_deg,
        el_min_deg=float(el_min_deg),
        el_max_deg=float(el_max_deg),
        az_start_deg=float(frame.az_start_deg),
        az_span_deg=float(min(frame.az_span_deg, 360.0)),
    )


def first_visible_object_azimuth(buf: PanoramaBuffers) -> float | None:
    """Azimut (centre de l'arc minimal) du premier objet visible (plus petit indice), ou None."""
    ids = buf.ids
    obj = ids[ids >= SurfaceClass.OBJECT_BASE]
    if obj.size == 0:
        return None
    first = int(np.min(obj))
    cols = np.nonzero((ids == first).any(axis=0))[0]
    az = buf.spec.azimuths()[cols]
    ang = np.radians(az)
    mean = math.degrees(math.atan2(float(np.sin(ang).mean()), float(np.cos(ang).mean())))
    return float(np.mod(mean, 360.0))


GROUND_FILL_BLOCKS_M = (4.0, 8.0, 16.0, 32.0, 64.0)  # pyramide des médianes de sol
GROUND_FILL_MIN_BLOCKS = 5  # blocs de sol requis sur les 3×3 voisins pour accepter un niveau
GROUND_FILL_TEXTURE = 0.05  # amplitude relative (écart-type) de la texture de luminance
GROUND_HALO_M = 1.5  # liseré autour du sursol où les couleurs aberrantes sont remplacées
GROUND_HALO_COLOR_DIFF = 45.0  # écart RGB (euclidien) au sol local jugé aberrant


def _nan_block_median(rgb: np.ndarray, b: int, min_frac: float = 0.25) -> np.ndarray:
    """Médiane par blocs b×b des pixels non NaN (NaN si moins de `min_frac` valides)."""
    rows, cols = rgb.shape[:2]
    nr, nc = -(-rows // b), -(-cols // b)
    pad = np.full((nr * b, nc * b, 3), np.nan, np.float32)
    pad[:rows, :cols] = rgb
    blocks = pad.reshape(nr, b, nc, b, 3).transpose(0, 2, 1, 3, 4).reshape(nr, nc, b * b, 3)
    frac = np.isfinite(blocks[..., 0]).mean(axis=2)
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # blocs entièrement masqués
        med = np.nanmedian(blocks, axis=2)
    med[frac < min_frac] = np.nan
    return np.asarray(med, np.float32)


def _nan_window_median3(grid: np.ndarray, min_valid: int) -> np.ndarray:
    """Médiane 3×3 ignorant les NaN ; NaN si moins de `min_valid` voisins valides."""
    pad = np.pad(grid, ((1, 1), (1, 1), (0, 0)), constant_values=np.nan)
    win = np.lib.stride_tricks.sliding_window_view(pad, (3, 3), axis=(0, 1))
    win = win.reshape(*grid.shape, 9)
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        med = np.nanmedian(win, axis=-1)
    med[np.isfinite(win[:, :, 0, :]).sum(axis=-1) < min_valid] = np.nan
    return np.asarray(med, np.float32)


def _upsample(grid: np.ndarray, b_from: int, b_to: int, shape: tuple[int, int]) -> np.ndarray:
    """Rééchantillonnage bilinéaire d'une grille de blocs `b_from` vers des blocs `b_to`
    (tailles en pixels de l'ortho) ; `shape` = forme de la grille cible."""
    r = (np.arange(shape[0]) + 0.5) * b_to / b_from - 0.5
    c = (np.arange(shape[1]) + 0.5) * b_to / b_from - 0.5
    rr, cc = np.meshgrid(r, c, indexing="ij")
    return np.stack(
        [
            ndimage.map_coordinates(grid[..., k], [rr, cc], order=1, mode="nearest")
            for k in (0, 1, 2)
        ],
        axis=-1,
    ).astype(np.float32)


def _ground_color_field(ground: np.ndarray, res: float) -> tuple[np.ndarray, int]:
    """Couleur de sol médiane locale (grille de blocs les plus fins, taille en pixels).

    Pyramide de médianes par blocs (`GROUND_FILL_BLOCKS_M`) puis médiane 3×3 : un niveau
    n'est retenu que si assez de blocs voisins sont du sol, sinon le niveau plus grossier
    (rééchantillonné) prend le relais ; au sommet, médiane globale du sol. Un toit de 15 m
    prend ainsi la teinte du sol sur ~25–50 m, pas celle du liseré qui le borde.
    """
    sizes = sorted({max(1, int(round(m / res))) for m in GROUND_FILL_BLOCKS_M}, reverse=True)
    glob = np.nanmedian(ground.reshape(-1, 3), axis=0).astype(np.float32)
    field: np.ndarray | None = None
    b_prev = 0
    for b in sizes:
        lvl = _nan_window_median3(_nan_block_median(ground, b), GROUND_FILL_MIN_BLOCKS)
        base = (
            np.broadcast_to(glob, lvl.shape).copy()
            if field is None
            else _upsample(field, b_prev, b, lvl.shape[:2])
        )
        ok = np.isfinite(lvl[..., 0])
        field = np.where(ok[..., None], lvl, base)
        b_prev = b
    assert field is not None
    return field, b_prev


def _ground_texture(shape: tuple[int, int], res: float, seed: int = 0) -> np.ndarray:
    """Bruit de luminance cohérent (écart-type 1) : grain ~0,3 m + ondulations ~1,5 m.
    Graine fixe : rendu reproductible."""
    rng = np.random.default_rng(seed)
    fine = ndimage.gaussian_filter(rng.standard_normal(shape).astype(np.float32), 0.3 / res)
    broad = ndimage.gaussian_filter(rng.standard_normal(shape).astype(np.float32), 1.5 / res)
    n = fine / max(float(fine.std()), 1e-6) + 0.7 * broad / max(float(broad.std()), 1e-6)
    return np.asarray(n / max(float(n.std()), 1e-6), np.float32)


def ground_ortho(scene: TerrainScene, threshold_m: float = ABOVE_GROUND_THRESHOLD_M) -> Raster:
    """Ortho « sol nu » : les pixels sur du sursol (MNH > seuil : toits, houppiers, masque
    élargi de 0,6 m) prennent la couleur de sol MÉDIANE locale (`_ground_color_field`,
    interpolée), modulée par une légère texture de luminance ; dans un liseré de 1,5 m autour
    du sursol, les pixels très différents du sol local (débords de toit, murs, ombres) sont
    traités de même. Plus neutre qu'un plus proche voisin, qui étire en taches les liserés
    clairs bordant les toits. Ortho inchangée sans sursol."""
    ortho = scene.ortho
    if ortho is None or ortho.data.ndim != 3:
        raise ValueError("ortho couleur requise")
    X, Y = ortho.cell_centers()
    chm = GridSampler(scene.canopy_height()).nearest(X, Y)
    above = np.nan_to_num(chm, nan=0.0) > threshold_m
    if not above.any() or above.all():
        return ortho
    # bords de toits / houppiers (calage ortho-LiDAR ≈ 0,5 m) : masque élargi de 0,6 m
    above = ndimage.binary_dilation(above, iterations=max(1, int(round(0.6 / ortho.res))))
    if above.all():
        return ortho
    rgb = np.asarray(ortho.data[..., :3], dtype=np.float32)
    ground = np.where(above[..., None], np.nan, rgb).astype(np.float32)
    coarse, b = _ground_color_field(ground, ortho.res)

    def field_at(rr: np.ndarray, cc: np.ndarray) -> np.ndarray:
        pos = [(rr + 0.5) / b - 0.5, (cc + 0.5) / b - 0.5]
        return np.stack(
            [
                ndimage.map_coordinates(coarse[..., k], pos, order=1, mode="nearest")
                for k in range(3)
            ],
            axis=-1,
        )

    # liseré : débords de toiture, murs, ombres portées (calage ortho/LiDAR imparfait) ; un
    # pixel du voisinage du sursol très différent du sol local est traité comme le sursol
    ring = ndimage.binary_dilation(above, iterations=max(1, int(round(GROUND_HALO_M / ortho.res))))
    hr, hc = np.nonzero(ring & ~above)
    if hr.size:
        diff = np.linalg.norm(rgb[hr, hc] - field_at(hr, hc), axis=-1)
        odd = np.zeros_like(above)
        odd[hr, hc] = diff > GROUND_HALO_COLOR_DIFF
        # franges : un pixel de plus autour des pixels aberrants (dans le liseré)
        above = above | (ndimage.binary_dilation(odd) & ring)
    rr, cc = np.nonzero(above)
    fill = field_at(rr, cc)
    tex = _ground_texture(above.shape, ortho.res)[rr, cc]
    fill *= (1.0 + GROUND_FILL_TEXTURE * np.clip(tex, -3.0, 3.0))[:, None]
    out = np.array(ortho.data, copy=True)
    out[rr, cc, :3] = np.clip(np.rint(fill), 0, 255).astype(out.dtype)
    return Raster(out, ortho.transform, ortho.crs, ortho.provenance)


def bare_earth_scene(scene: TerrainScene, recolor_ortho: bool = True) -> TerrainScene:
    """Scène « sol nu » : MNS := MNT (même grille) ; `recolor_ortho` : ortho sans toits ni
    houppiers plaqués au sol (`ground_ortho`). Le reste est partagé (copie superficielle)."""
    ortho = scene.ortho
    if recolor_ortho and ortho is not None and ortho.data.ndim == 3:
        ortho = ground_ortho(scene)
    return replace(scene, dsm=scene.dtm, ortho=ortho)


def render_scene_for(scene: TerrainScene, relief: str) -> TerrainScene:
    """Scène de rendu et d'évaluation pour le mode `relief` (« sol » : MNT seul)."""
    return bare_earth_scene(scene) if validate_relief(relief) == "sol" else scene


__all__ = [
    "DEFAULT_RELIEF",
    "DEFAULT_VIEW_CENTER_DEG",
    "DEFAULT_VIEW_EL_MAX_DEG",
    "DEFAULT_VIEW_EL_MIN_DEG",
    "DEFAULT_VIEW_FOV_DEG",
    "DEFAULT_VIEW_MARGIN_DEG",
    "DEFAULT_VIEW_RES_DEG",
    "RELIEF_MODES",
    "VIEW_EL_LIMIT_DEG",
    "ViewFrame",
    "bare_earth_scene",
    "first_visible_object_azimuth",
    "ground_ortho",
    "render_scene_for",
    "validate_relief",
    "validate_view_field",
    "view_frames",
    "view_spec",
]
