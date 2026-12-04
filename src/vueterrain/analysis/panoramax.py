"""Contrôle visuel par photo 360° Panoramax : ligne d'horizon calculée superposée.

L'horizon est recalculé depuis la position de la PHOTO (pas du point de vue) sur la cascade
de DEM, puis projeté dans l'image équirectangulaire en supposant :
* colonne centrale = `view:azimuth` de la photo (cap de la caméra, **nord vrai**), azimut
  croissant vers la droite, 360° sur la largeur ; le cap est converti au nord du quadrillage
  L93 (convergence des méridiens au point de la photo) avant projection de l'horizon, qui est
  calculé en azimuts quadrillage ;
* ligne centrale = horizontale (caméra de niveau ; tangage/roulis inconnus), 180° sur la
  hauteur.
L'image produite est une œuvre dérivée de la photo : elle reste sous CC-BY-SA 4.0 (auteur
indiqué). Verdict : « non concluant » si la photo est loin du point de vue
(> `max_conclusive_distance_m`) ou si l'horizon calculé n'a pas de relief identifiable
(amplitude < `min_relief_amplitude_deg`) ; sinon « à juger visuellement » (pas de détection
automatique de la ligne de ciel dans la photo).
La photo étant prise au sol (souvent depuis un véhicule), les obstacles proches (bâti,
arbres) masquent souvent le relief : la ligne calculée est celle de la cascade de DEM (relief
nu pour les anneaux en MNT, végétation incluse pour un anneau en MNS).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from numpy.typing import ArrayLike, NDArray
from PIL import Image, ImageDraw

from vueterrain.analysis.attributions import ATTRIBUTION_PANORAMAX
from vueterrain.analysis.images import AZ_NAMES, font
from vueterrain.domain import HorizonProfile, Raster, Viewpoint
from vueterrain.horizon import NO_DATA_ELEVATION_DEG, combined_horizon
from vueterrain.viewshed.north import meridian_convergence_deg, true_to_grid_azimuth

if TYPE_CHECKING:
    from vueterrain.acquisition import Panoramax360

F64 = NDArray[np.float64]
DEFAULT_CAMERA_HEIGHT_M = 2.0  # caméra sur perche / toit de véhicule (inconnue)


@dataclass(slots=True)
class PanoramaxCheck:
    """Résultat du contrôle Panoramax pour un point de vue."""

    viewpoint_id: str
    photo_id: str
    photo_distance_m: float
    photo_x: float
    photo_y: float
    heading_deg: float  # cap de la photo, nord vrai (métadonnées view:azimuth)
    heading_grid_deg: float  # même cap, nord du quadrillage L93
    convergence_deg: float  # γ au point de la photo (az_vrai = az_quadrillage + γ)
    path: Path
    horizon: HorizonProfile
    attribution: str
    license: str
    producer: str | None = None
    datetime: str | None = None
    notes: list[str] = field(default_factory=list)
    conclusive: bool = False
    verdict: str = ""
    relief_amplitude_deg: float = 0.0


DERIVATIVE_NOTICE = (
    "Image de contrôle = œuvre dérivée de la photo Panoramax, diffusée sous CC-BY-SA 4.0 "
    "(mêmes conditions, auteur crédité)."
)


def photo_column_azimuth(u: ArrayLike, width: int, heading_grid_deg: float) -> F64:
    """Azimut quadrillage du centre de la colonne `u` d'une photo équirectangulaire 360°."""
    uu = np.asarray(u, dtype=np.float64)
    return np.asarray(np.mod(heading_grid_deg + (uu + 0.5) / width * 360.0 - 180.0, 360.0))


def overlay_horizon(
    photo: Image.Image,
    profile: HorizonProfile,
    heading_deg: float,
    caption: Sequence[str] = (),
) -> Image.Image:
    """Dessine la ligne d'horizon (rouge) et les repères d'azimut sur une photo 360°.

    `heading_deg` : cap de la colonne centrale dans le MÊME repère que `profile` (quadrillage
    L93) ; les repères N/E/S/O dessinés sont ceux du quadrillage.
    """
    img = photo.convert("RGB")
    W, H = img.size
    d = ImageDraw.Draw(img)
    u = np.arange(W, dtype=np.float64)
    az = photo_column_azimuth(u, W, heading_deg)
    el = profile.elevation_at(az)
    v = (90.0 - el) / 180.0 * H
    ok = el > NO_DATA_ELEVATION_DEG + 1e-6
    lw = max(1, W // 1500)
    seg: list[tuple[float, float]] = []
    for i in range(W):
        if ok[i]:
            seg.append((float(u[i]), float(v[i])))
        elif seg:
            d.line(seg, fill=(255, 0, 0), width=lw)
            seg = []
    if len(seg) > 1:
        d.line(seg, fill=(255, 0, 0), width=lw)
    y0 = H / 2
    for x in range(0, W, 12):  # horizontale géométrique (pointillés)
        d.line([(x, y0), (x + 5, y0)], fill=(255, 255, 0), width=1)
    fsize = max(12, H // 60)
    f = font(fsize)
    for a in range(0, 360, 10):
        x = (np.mod(a - heading_deg + 180.0, 360.0)) / 360.0 * W
        name = AZ_NAMES.get(a)
        d.line([(x, 0), (x, H // 80 if name is None else H // 40)], fill=(255, 255, 255), width=lw)
        if name or a % 30 == 0:
            d.text(
                (x + 3, 2),
                name or f"{a}",
                fill=(255, 255, 255),
                font=f,
                stroke_width=2,
                stroke_fill=(0, 0, 0),
            )
    for i, line in enumerate(caption):
        d.text(
            (6, H - (len(caption) - i) * (fsize + 4) - 4),
            line,
            fill=(255, 255, 255),
            font=f,
            stroke_width=2,
            stroke_fill=(0, 0, 0),
        )
    return img


def panoramax_control(
    photo: Panoramax360,
    dems: Sequence[Raster],
    out_path: str | Path,
    viewpoint_id: str = "",
    camera_height_m: float = DEFAULT_CAMERA_HEIGHT_M,
    horizon_fn: Callable[..., HorizonProfile] = combined_horizon,
    max_conclusive_distance_m: float = 1_000.0,
    min_relief_amplitude_deg: float = 0.5,
) -> PanoramaxCheck:
    """Calcule l'horizon depuis la photo et écrit l'image de contrôle (JPEG)."""
    notes: list[str] = []
    heading = photo.azimuth
    if heading is None:
        heading = 0.0
        notes.append("view:azimuth absent : cap supposé 0° (nord au centre)")
    gamma = meridian_convergence_deg(photo.x, photo.y)
    heading_grid = float(true_to_grid_azimuth(heading, photo.x, photo.y))
    notes.append(
        "Le cap des métadonnées (boussole/GNSS de la caméra) peut être faux de plusieurs "
        "degrés ; un décalage horizontal uniforme de la ligne rouge en est le signe."
    )
    vp = Viewpoint(f"photo_{photo.id}", photo.x, photo.y, eye_height=camera_height_m)
    profile = horizon_fn(dems, vp, 0.1)
    far = profile.distances_m > 2_000.0
    el_far = profile.elevations_deg[far & (profile.elevations_deg > NO_DATA_ELEVATION_DEG)]
    amplitude = float(np.max(el_far) - np.min(el_far)) if el_far.size else 0.0
    reasons = []
    if photo.distance_m > max_conclusive_distance_m:
        reasons.append(
            f"photo à {fmt_distance(photo.distance_m)} du point de vue "
            f"(> {fmt_distance(max_conclusive_distance_m)}) : elle ne contrôle pas l'horizon "
            "du point de vue lui-même"
        )
    if amplitude < min_relief_amplitude_deg:
        reasons.append(
            f"horizon calculé sans relief identifiable au-delà de 2 km (amplitude "
            f"{amplitude:.2f}° < {min_relief_amplitude_deg:g}°)"
        )
    conclusive = not reasons
    verdict = (
        "Contrôle non concluant : " + " ; ".join(reasons) + "."
        if reasons
        else "Contrôle exploitable : comparer visuellement la ligne rouge aux crêtes de la photo."
    )
    with Image.open(photo.path) as im:
        W, H = im.size
        if abs(W / H - 2.0) > 0.05:
            notes.append(f"image {W}×{H} non équirectangulaire 2:1 : superposition approximative")
        caption = [
            f"Horizon calculé (cascade de DEM, caméra {camera_height_m:g} m) depuis la photo "
            f"{photo.id[:8]}…, cap {heading:.1f}° vrai = {heading_grid:.1f}° quadrillage L93 "
            f"(γ = {gamma:+.2f}°), à {fmt_distance(photo.distance_m)} du PV",
            f"Photo : {ATTRIBUTION_PANORAMAX} – {photo.producer or 'contributeur inconnu'}"
            f" – {photo.license or 'licence non précisée'} – {(photo.datetime or '')[:10]}"
            " – image dérivée CC-BY-SA 4.0",
        ]
        img = overlay_horizon(im, profile, heading_grid, caption)
    p = Path(out_path)
    img.save(p, quality=90)
    return PanoramaxCheck(
        viewpoint_id=viewpoint_id,
        photo_id=photo.id,
        photo_distance_m=photo.distance_m,
        photo_x=photo.x,
        photo_y=photo.y,
        heading_deg=float(heading),
        heading_grid_deg=heading_grid,
        convergence_deg=gamma,
        path=p,
        horizon=profile,
        attribution=photo.attribution or ATTRIBUTION_PANORAMAX,
        license=photo.license,
        producer=photo.producer,
        datetime=photo.datetime,
        notes=notes,
        conclusive=conclusive,
        verdict=verdict,
        relief_amplitude_deg=amplitude,
    )


def fmt_distance(d_m: float) -> str:
    """Distance lisible : mètres sous 1 km, kilomètres au-delà."""
    return f"{d_m:.0f} m" if d_m < 1_000.0 else f"{d_m / 1000:.2f} km"


def find_control_photos(
    viewpoints: Sequence[Viewpoint], radius_m: float = 5_000.0, **kwargs: object
) -> dict[str, Panoramax360 | None]:
    """Photo 360° la plus proche de chaque point de vue (réseau : `find_nearest_360`)."""
    from vueterrain.acquisition import find_nearest_360

    return {
        v.id: find_nearest_360(v.x, v.y, radius_m, **kwargs)  # type: ignore[arg-type]
        for v in viewpoints
    }
