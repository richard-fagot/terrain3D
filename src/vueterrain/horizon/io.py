"""Sorties de l'horizon : CSV (azimut, élévation, distance de crête) et PNG (pillow)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from PIL.PngImagePlugin import PngInfo

from vueterrain.domain import REFRACTION_K, HorizonProfile, Provenance, Viewpoint
from vueterrain.horizon.compute import NO_DATA_ELEVATION_DEG

CSV_HEADER = "azimuth_deg,elevation_deg,distance_m"
FONT_CANDIDATES = ("DejaVuSans.ttf", "LiberationSans-Regular.ttf", "Arial.ttf", "arial.ttf")


@lru_cache(maxsize=32)
def ui_font(size: int = 12) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Police avec accents (DejaVu Sans si installée), sinon police intégrée de Pillow."""
    for name in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def provenance_lines(provenance: Sequence[Provenance]) -> list[str]:
    """Une ligne lisible par source (dédoublonnée) : source, couche, résolution, licence."""
    out: list[str] = []
    for p in provenance:
        line = (
            f"{p.source} [{p.layer}] {p.resolution:g} m"
            f"{' (repli)' if p.fallback_used else ''} - {p.attribution} - {p.license}"
        )
        if line not in out:
            out.append(line)
    return out


def write_horizon_csv(
    profile: HorizonProfile,
    path: str | Path,
    provenance: Sequence[Provenance] = (),
    viewpoint: Viewpoint | None = None,
    attributions: Sequence[str] = (),
    convergence_deg: float | None = None,
    cascade: str = "",
) -> Path:
    """CSV (azimut, élévation, distance de crête) précédé de métadonnées en commentaires
    (`#`) : point de vue, paramètres, sources, licences et attributions."""
    p = Path(path)
    meta = [
        "VueTerrain - profil d'horizon (élévation apparente corrigée courbure + réfraction ; "
        "distance horizontale de crête)",
        "azimuth_deg: degrés depuis le NORD DU QUADRILLAGE LAMBERT-93 (EPSG:2154), sens horaire",
    ]
    if convergence_deg is not None:
        meta.append(
            f"meridian_convergence_deg: {convergence_deg:+.4f} "
            "(azimut vrai = azimut quadrillage + convergence)"
        )
    meta.append(f"viewpoint: {profile.viewpoint_id}")
    if cascade:
        meta.append(f"dem_cascade: {cascade}")
    if viewpoint is not None:
        eye = f" eye_z={viewpoint.eye_z:.2f}" if viewpoint.ground_z is not None else ""
        meta.append(f"position_l93: x={viewpoint.x:.2f} y={viewpoint.y:.2f}{eye} (NGF-IGN69)")
    meta.append(f"max_distance_m: {profile.max_distance_m:.0f}")
    meta.append(f"refraction_k: {profile.refraction_k:g}")
    meta += [f"source: {line}" for line in provenance_lines(provenance)]
    meta += [f"attribution: {a}" for a in attributions]
    data = np.column_stack([profile.azimuths_deg, profile.elevations_deg, profile.distances_m])
    header = "\n".join(f"# {m}" for m in meta) + "\n" + CSV_HEADER
    np.savetxt(p, data, delimiter=",", header=header, comments="", fmt=["%.3f", "%.6f", "%.2f"])
    return p


def read_horizon_csv(
    path: str | Path,
    viewpoint_id: str = "",
    max_distance_m: float = 50_000.0,
    refraction_k: float = REFRACTION_K,
) -> HorizonProfile:
    """Relit un CSV d'horizon (azimut, élévation, distance) ; lignes `#` ignorées."""
    lines = [
        ln
        for ln in Path(path).read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.startswith("#") and not ln.startswith("azimuth")
    ]
    arr = np.loadtxt(lines, delimiter=",", ndmin=2)
    return HorizonProfile(
        viewpoint_id=viewpoint_id,
        azimuths_deg=arr[:, 0].astype(np.float64),
        elevations_deg=arr[:, 1].astype(np.float64),
        distances_m=arr[:, 2].astype(np.float64),
        max_distance_m=max_distance_m,
        refraction_k=refraction_k,
    )


def horizon_to_image(
    profile: HorizonProfile,
    width: int = 1800,
    height: int = 360,
    attributions: Sequence[str] = (),
    note: str = "",
) -> Image.Image:
    """Silhouette d'horizon (azimut 0 = nord à gauche) sur fond de ciel.

    Graduations : azimuts tous les 10° (libellés N/E/S/O et tous les 30°), élévations ;
    attributions en pied d'image.
    """
    el = np.where(profile.elevations_deg <= NO_DATA_ELEVATION_DEG, np.nan, profile.elevations_deg)
    valid = el[np.isfinite(el)]
    lo = float(valid.min()) if valid.size else -1.0
    hi = float(valid.max()) if valid.size else 1.0
    span = max(hi - lo, 0.5)
    lo, hi = lo - 0.25 * span, hi + 0.35 * span
    font = ui_font(12)
    n_attr = len(attributions)
    margin_l, margin_b = 44, 18 + 14 * n_attr
    plot_w, plot_h = width - margin_l, height - margin_b
    img = Image.new("RGB", (width, height), (255, 255, 255))
    t = np.linspace(0.0, 1.0, plot_h)[:, None]
    top, bottom = np.array([70, 130, 200]), np.array([200, 225, 245])
    sky = (top * (1 - t) + bottom * t).astype(np.uint8)
    img.paste(Image.fromarray(np.repeat(sky[:, None, :], plot_w, axis=1)), (margin_l, 0))
    draw = ImageDraw.Draw(img)
    cols = np.linspace(0.0, 360.0, plot_w, endpoint=False)
    e = profile.elevation_at(cols)
    e = np.where(e <= NO_DATA_ELEVATION_DEG + 1e-9, lo, e)
    ys = (hi - e) / (hi - lo) * plot_h
    pts = [(float(margin_l + i), float(y)) for i, y in enumerate(ys)]
    poly = [(float(margin_l), float(plot_h)), *pts, (float(width - 1), float(plot_h))]
    draw.polygon(poly, fill=(95, 110, 85))
    draw.line(pts, fill=(30, 35, 25), width=1)
    # Élévations : pas « rond » adapté à l'étendue
    step = next(s for s in (0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0) if (hi - lo) / s <= 8)
    v = math.ceil(lo / step) * step
    while v <= hi:
        y = (hi - v) / (hi - lo) * plot_h
        col = (255, 255, 255) if abs(v) < 1e-9 else (225, 232, 240)
        draw.line([(margin_l, y), (width, y)], fill=col, width=1)
        draw.text((2, y - 6), f"{v:+.1f}°", fill=(0, 0, 0), font=font)
        v += step
    names = {0: "N", 90: "E", 180: "S", 270: "O"}
    for a in range(0, 360, 10):
        x = margin_l + a / 360.0 * plot_w
        major = a % 30 == 0
        draw.line([(x, plot_h), (x, plot_h + (6 if major else 3))], fill=(0, 0, 0), width=1)
        if major:
            draw.line([(x, 0), (x, plot_h)], fill=(230, 230, 230), width=1)
            draw.text((x + 2, plot_h + 2), names.get(a, f"{a}°"), fill=(0, 0, 0), font=font)
    draw.text(
        (margin_l + 4, 4),
        f"Horizon - PV {profile.viewpoint_id} - portée {profile.max_distance_m / 1000:.0f} km"
        f" - azimuts : nord du quadrillage L93{(' - ' + note) if note else ''}",
        fill=(0, 0, 0),
        font=font,
    )
    for i, line in enumerate(attributions):
        draw.text((4, plot_h + 18 + 14 * i), line, fill=(60, 60, 60), font=font)
    return img


def horizon_to_png(
    profile: HorizonProfile,
    path: str | Path,
    width: int = 1800,
    height: int = 360,
    attributions: Sequence[str] = (),
    note: str = "",
) -> Path:
    """PNG de l'horizon ; attributions dessinées ET dans les métadonnées PNG (tEXt)."""
    p = Path(path)
    info = PngInfo()
    info.add_text("Software", "VueTerrain")
    if attributions:
        info.add_text("Copyright", " ; ".join(attributions))
    horizon_to_image(profile, width, height, attributions, note).save(p, pnginfo=info)
    return p
