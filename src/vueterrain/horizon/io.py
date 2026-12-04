"""Sorties de l'horizon : CSV (azimut, élévation, distance de crête) et PNG (pillow)."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from vueterrain.domain import REFRACTION_K, HorizonProfile
from vueterrain.horizon.compute import NO_DATA_ELEVATION_DEG

CSV_HEADER = "azimuth_deg,elevation_deg,distance_m"


def write_horizon_csv(profile: HorizonProfile, path: str | Path) -> Path:
    p = Path(path)
    data = np.column_stack([profile.azimuths_deg, profile.elevations_deg, profile.distances_m])
    np.savetxt(p, data, delimiter=",", header=CSV_HEADER, comments="", fmt=["%.3f", "%.6f", "%.2f"])
    return p


def read_horizon_csv(
    path: str | Path,
    viewpoint_id: str = "",
    max_distance_m: float = 50_000.0,
    refraction_k: float = REFRACTION_K,
) -> HorizonProfile:
    arr = np.loadtxt(Path(path), delimiter=",", skiprows=1, ndmin=2)
    return HorizonProfile(
        viewpoint_id=viewpoint_id,
        azimuths_deg=arr[:, 0].astype(np.float64),
        elevations_deg=arr[:, 1].astype(np.float64),
        distances_m=arr[:, 2].astype(np.float64),
        max_distance_m=max_distance_m,
        refraction_k=refraction_k,
    )


def horizon_to_image(profile: HorizonProfile, width: int = 1800, height: int = 360) -> Image.Image:
    """Silhouette d'horizon (azimut 0 à gauche, nord) sur fond de ciel, graduée tous les 30°."""
    el = np.where(
        profile.elevations_deg <= NO_DATA_ELEVATION_DEG, np.nan, profile.elevations_deg
    )
    valid = el[np.isfinite(el)]
    lo = float(valid.min()) if valid.size else -1.0
    hi = float(valid.max()) if valid.size else 1.0
    span = max(hi - lo, 0.5)
    lo, hi = lo - 0.25 * span, hi + 0.35 * span
    margin_b = 18
    plot_h = height - margin_b
    img = Image.new("RGB", (width, height), (255, 255, 255))
    # Ciel en dégradé
    t = np.linspace(0.0, 1.0, plot_h)[:, None]
    top, bottom = np.array([70, 130, 200]), np.array([200, 225, 245])
    sky = (top * (1 - t) + bottom * t).astype(np.uint8)
    img.paste(Image.fromarray(np.repeat(sky[:, None, :], width, axis=1).reshape(plot_h, width, 3)))
    draw = ImageDraw.Draw(img)
    cols = np.linspace(0.0, 360.0, width, endpoint=False)
    e = profile.elevation_at(cols)
    e = np.where(e <= NO_DATA_ELEVATION_DEG + 1e-9, lo, e)
    ys = (hi - e) / (hi - lo) * plot_h
    poly = [(0.0, float(plot_h))] + [(float(i), float(y)) for i, y in enumerate(ys)]
    poly.append((float(width - 1), float(plot_h)))
    draw.polygon(poly, fill=(95, 110, 85))
    draw.line([(float(i), float(y)) for i, y in enumerate(ys)], fill=(30, 35, 25), width=1)
    # Horizontale 0°
    if lo < 0.0 < hi:
        y0 = hi / (hi - lo) * plot_h
        draw.line([(0, y0), (width, y0)], fill=(255, 255, 255), width=1)
    names = {0: "N", 90: "E", 180: "S", 270: "O"}
    for a in range(0, 360, 30):
        x = a / 360.0 * width
        draw.line([(x, 0), (x, plot_h)], fill=(230, 230, 230), width=1)
        draw.text((x + 2, plot_h + 3), names.get(a, f"{a}"), fill=(0, 0, 0))
    draw.text((4, 4), f"{hi:.2f}°", fill=(0, 0, 0))
    draw.text((4, plot_h - 14), f"{lo:.2f}°", fill=(255, 255, 255))
    if not math.isnan(hi):
        draw.text((width - 160, 4), f"PV {profile.viewpoint_id}", fill=(0, 0, 0))
    return img


def horizon_to_png(
    profile: HorizonProfile, path: str | Path, width: int = 1800, height: int = 360
) -> Path:
    p = Path(path)
    horizon_to_image(profile, width, height).save(p)
    return p
