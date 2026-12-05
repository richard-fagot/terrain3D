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


def ground_ortho(scene: TerrainScene, threshold_m: float = ABOVE_GROUND_THRESHOLD_M) -> Raster:
    """Ortho « sol nu » : les pixels sur du sursol (MNH > seuil : toits, houppiers, masque
    élargi de 0,6 m) prennent la couleur du pixel de sol le plus proche, lissée (un toit ne doit
    pas être plaqué sur le sol). Ortho inchangée sans sursol."""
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
    _, (ri, ci) = ndimage.distance_transform_edt(above, return_indices=True)
    rgb = np.asarray(ortho.data[..., :3])
    filled = rgb[ri, ci].astype(np.float32)
    sigma = 1.5 / max(ortho.res, 1e-3)  # ≈ 1,5 m : teinte de sol diffuse, sans motif
    smooth = np.stack([ndimage.gaussian_filter(filled[..., k], sigma) for k in range(3)], axis=-1)
    out = np.array(ortho.data, copy=True)
    out[..., :3][above] = np.clip(smooth[above], 0, 255).astype(out.dtype)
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
