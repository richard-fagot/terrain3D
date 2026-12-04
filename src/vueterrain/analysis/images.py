"""Images des résultats (pillow) : panoramas gradués, diff surligné, zoom secteur, heatmap.

Conventions : panorama colonne 0 = azimut `spec.az_start_deg` (nord), ligne 0 = élévation max.
Toutes les images portent les attributions en pied (et dans les métadonnées PNG).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageDraw, ImageFont
from PIL.PngImagePlugin import PngInfo

from vueterrain.domain import (
    CandidatePosition,
    PanoramaBuffers,
    Raster,
    SceneObject,
    SurfaceClass,
    Viewpoint,
)
from vueterrain.horizon import ui_font

F64 = NDArray[np.float64]
U8 = NDArray[np.uint8]

AZ_NAMES = {0: "N", 45: "NE", 90: "E", 135: "SE", 180: "S", 225: "SO", 270: "O", 315: "NO"}
HIGHLIGHT = np.array([255.0, 30.0, 30.0])


def font(size: int = 12) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Police d'interface de taille `size` (délègue à `ui_font`)."""
    return ui_font(size)


def save_png(img: Image.Image, path: str | Path, attributions: Sequence[str] = ()) -> Path:
    """PNG avec attributions dans les métadonnées (tEXt « Copyright »)."""
    p = Path(path)
    info = PngInfo()
    info.add_text("Software", "VueTerrain")
    if attributions:
        info.add_text("Copyright", " ; ".join(attributions))
    img.save(p, pnginfo=info)
    return p


def _footer(draw: ImageDraw.ImageDraw, y0: int, lines: Sequence[str], x0: int = 4) -> None:
    f = font(11)
    for i, line in enumerate(lines):
        draw.text((x0, y0 + 13 * i), line, fill=(70, 70, 70), font=f)


def graduated(
    color: U8,
    az_cols: F64,
    el_rows: F64,
    title: str = "",
    attributions: Sequence[str] = (),
    scale: int = 1,
    el_step: float = 5.0,
) -> Image.Image:
    """Encadre une image équirectangulaire (H, W, 3) de graduations.

    `az_cols` (W,) : azimut du centre de chaque colonne ; `el_rows` (H,) : élévation du
    centre de chaque ligne. Azimuts : graduation tous les 10° (libellé numérique) avec
    N/NE/E/SE/S/SO/O/NO ; élévations tous les `el_step` degrés. `scale` agrandit l'image
    (plus proche voisin) avant d'ajouter les marges.
    """
    h0, w0 = color.shape[:2]
    pano = Image.fromarray(color)
    if scale != 1:
        pano = pano.resize((w0 * scale, h0 * scale), Image.Resampling.NEAREST)
    w, h = pano.size
    ml, mt, mb = 52, 34 if title else 20, 22 + 13 * len(attributions)
    img = Image.new("RGB", (w + ml + 8, h + mt + mb), (255, 255, 255))
    img.paste(pano, (ml, mt))
    d = ImageDraw.Draw(img)
    f = font(12)
    if title:
        d.text((ml, 2), title, fill=(0, 0, 0), font=font(13))
    # Azimuts : on repère les colonnes où l'azimut (déroulé) franchit un multiple de 10°
    az_u = np.unwrap(np.radians(az_cols))
    az_deg = np.degrees(az_u)
    res_az = float(np.median(np.diff(az_deg))) if az_deg.size > 1 else 1.0
    edge0 = az_deg[0] - res_az / 2
    for k in range(math.ceil(edge0 / 10.0), math.floor((az_deg[-1] + res_az / 2) / 10.0) + 1):
        a = k * 10.0
        x = ml + (a - edge0) / res_az * scale
        a360 = int(round(a)) % 360
        name = AZ_NAMES.get(a360)
        major = name is not None
        for y_a, y_b in ((mt - 5 - 3 * major, mt), (mt + h, mt + h + 5 + 3 * major)):
            d.line([(x, y_a), (x, y_b)], fill=(0, 0, 0), width=1)
        label = name if name else f"{a360}"
        tw = d.textlength(label, font=f)
        col = (180, 0, 0) if major else (0, 0, 0)
        d.text((x - tw / 2, mt + h + 8), label, fill=col, font=f)
        if major:
            d.text((x - tw / 2, mt - 20), label, fill=col, font=f)
    # Élévations
    res_el = float(el_rows[0] - el_rows[1]) if el_rows.size > 1 else 1.0
    top = el_rows[0] + res_el / 2
    bot = el_rows[-1] - res_el / 2
    v = math.ceil(bot / el_step) * el_step
    while v <= top + 1e-9:
        y = mt + (top - v) / res_el * scale
        d.line([(ml - 6, y), (ml, y)], fill=(0, 0, 0), width=1)
        d.text((2, y - 7), f"{v:+.0f}°" if el_step >= 1 else f"{v:+.1f}°", fill=(0, 0, 0), font=f)
        if abs(v) < 1e-9:  # horizontale : pointillés discrets
            for x in range(ml, ml + w, 12):
                d.line([(x, y), (x + 4, y)], fill=(255, 255, 255), width=1)
        v += el_step
    _footer(d, mt + h + 24, attributions, ml)
    return img


def panorama_image(
    buf: PanoramaBuffers, title: str = "", attributions: Sequence[str] = ()
) -> Image.Image:
    """Panorama complet gradué (couleur requise)."""
    if buf.color is None:
        raise ValueError("Panorama sans couleur")
    return graduated(buf.color, buf.spec.azimuths(), buf.spec.elevations(), title, attributions)


def object_highlight(
    reference: PanoramaBuffers, after: PanoramaBuffers, n_objects: int
) -> tuple[U8, NDArray[np.bool_]]:
    """Image de différence : référence assourdie, objets en rouge, contour jaune."""
    if reference.color is None or after.color is None:
        raise ValueError("Panoramas sans couleur")
    ref = reference.color.astype(np.float64)
    gray = ref.mean(axis=2, keepdims=True)
    out = 0.35 * ref + 0.35 * gray + 0.3 * 255.0
    mask = after.ids >= SurfaceClass.OBJECT_BASE
    if n_objects:
        aft = after.color.astype(np.float64)
        out[mask] = 0.4 * aft[mask] + 0.6 * HIGHLIGHT
        m = mask
        border = m & ~(np.roll(m, 1, 0) & np.roll(m, -1, 0) & np.roll(m, 1, 1) & np.roll(m, -1, 1))
        out[border] = (255.0, 230.0, 0.0)
    return np.clip(out, 0, 255).astype(np.uint8), mask


def diff_image(
    reference: PanoramaBuffers,
    after: PanoramaBuffers,
    objects: Sequence[SceneObject],
    title: str = "",
    attributions: Sequence[str] = (),
) -> Image.Image:
    """Panorama de différence gradué, objets surlignés et encadrés avec leur identifiant."""
    color, _ = object_highlight(reference, after, len(objects))
    img = graduated(
        color, reference.spec.azimuths(), reference.spec.elevations(), title, attributions
    )
    d = ImageDraw.Draw(img)
    ml, mt = 52, 34 if title else 20
    W = reference.spec.width
    for i, obj in enumerate(objects):
        m = after.object_mask(i)
        if not m.any():
            continue
        rows, cols = np.nonzero(m)
        c = np.unique(cols)
        gaps = np.diff(np.concatenate([c, [c[0] + W]]))
        start = int(c[(int(np.argmax(gaps)) + 1) % c.size])  # début de l'arc minimal
        span = int(W - (gaps.max() - 1))
        for x0 in {start, start - W} if start + span > W else {start}:
            r0, r1 = int(np.min(rows)), int(np.max(rows))
            box = (ml + x0 - 6, mt + r0 - 6, ml + x0 + span + 6, mt + r1 + 6)
            d.rectangle(box, outline=(255, 0, 0), width=2)
            d.text((box[0], box[1] - 15), obj.name or obj.id, fill=(255, 0, 0), font=font(12))
    return img


def sector_crop(
    buf: PanoramaBuffers,
    az_start: float,
    az_end: float,
    el_lo: float = -4.0,
    el_hi: float = 6.0,
    scale: int = 3,
    title: str = "",
    attributions: Sequence[str] = (),
    color: U8 | None = None,
) -> Image.Image:
    """Zoom gradué sur un secteur (arc horaire az_start -> az_end, passage 0/360 géré)."""
    spec = buf.spec
    src = buf.color if color is None else color
    if src is None:
        raise ValueError("Panorama sans couleur")
    span = float(np.mod(az_end - az_start, 360.0)) or 360.0
    c0 = int(math.floor(np.mod(az_start - spec.az_start_deg, 360.0) / spec.az_res_deg))
    cols = np.mod(np.arange(c0, c0 + int(round(span / spec.az_res_deg))), spec.width)
    el = spec.elevations()
    rows = np.nonzero((el >= el_lo) & (el <= el_hi))[0]
    crop = src[np.ix_(rows, cols)]
    az_c = np.asarray(
        spec.az_start_deg + (np.arange(c0, c0 + cols.size) + 0.5) * spec.az_res_deg,
        dtype=np.float64,
    )
    step = 1.0 if el_hi - el_lo <= 15 else 5.0
    return graduated(crop, az_c, el[rows], title, attributions, scale=scale, el_step=step)


# ---------------------------------------------------------------------- heatmap
def score_colormap(v: F64) -> F64:
    """0 (vert) -> 50 (jaune) -> 100 (rouge) ; entrée 0-100, sortie (…, 3) float."""
    stops = np.array([0.0, 25.0, 50.0, 75.0, 100.0])
    cols = np.array(
        [[26, 150, 65], [166, 217, 106], [255, 255, 140], [253, 174, 97], [215, 25, 28]],
        dtype=np.float64,
    )
    x = np.clip(v, 0.0, 100.0)
    return np.stack([np.interp(x, stops, cols[:, i]) for i in range(3)], axis=-1)


HATCH_PERIOD_PX = 8


def hatch(base: F64, mask: NDArray[np.bool_]) -> F64:
    """Rendu « exclu » : gris franc + hachures diagonales sombres (valeurs pour `mask`)."""
    h, w = mask.shape
    rr, cc = np.mgrid[0:h, 0:w]
    stripe = ((rr + cc) % HATCH_PERIOD_PX) < 2
    gray = 0.35 * base + 0.65 * 165.0
    out = np.where(stripe[..., None], 70.0, gray)
    return np.asarray(out[mask], dtype=np.float64)


def _clamped_text(
    d: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    size: tuple[int, int],
    fill: tuple[int, int, int],
    fnt: ImageFont.FreeTypeFont | ImageFont.ImageFont,
) -> None:
    """Texte à droite du point, basculé à gauche / recalé pour rester dans l'image."""
    x, y = xy
    left, top, right, bottom = d.textbbox((0, 0), text, font=fnt, stroke_width=2)
    tw, th = right - left, bottom - top
    x = x - 10 - tw if x + 10 + tw > size[0] - 2 else x + 10
    x = min(max(x, 2), size[0] - tw - 2)
    y = min(max(y - th / 2, 2), size[1] - th - 4)
    d.text((x, y), text, fill=fill, font=fnt, stroke_width=2, stroke_fill=(0, 0, 0))


def heatmap_overlay(
    heat: Raster,
    ortho: Raster | None,
    viewpoints: Sequence[Viewpoint] = (),
    initial: SceneObject | None = None,
    initial_score: float | None = None,
    best: Sequence[CandidatePosition] = (),
    template: SceneObject | None = None,
    title: str = "",
    attributions: Sequence[str] = (),
    alpha: float = 0.55,
    max_px: int = 1000,
) -> Image.Image:
    """Heatmap (score 0-100, NaN transparent) sur l'ortho, avec légende et repères.

    Repères : points de vue (triangles bleus), position initiale (emprise blanche), top N
    (emprises cyan numérotées). L'image couvre l'emprise de la heatmap.
    """
    bb = heat.bbox
    px_m = max(bb.width, bb.height) / max_px
    px_m = max(px_m, (ortho.res if ortho is not None else heat.res / 4))
    w = int(round(bb.width / px_m))
    h = int(round(bb.height / px_m))
    xs = bb.xmin + (np.arange(w) + 0.5) * px_m
    ys = bb.ymax - (np.arange(h) + 0.5) * px_m
    X, Y = np.meshgrid(xs, ys)

    def lookup(r: Raster) -> tuple[NDArray[np.int64], NDArray[np.int64], NDArray[np.bool_]]:
        rr, cc = r.transform.xy_to_rc(X, Y)
        ri, ci = np.rint(rr).astype(np.int64), np.rint(cc).astype(np.int64)
        ok = (ri >= 0) & (ri < r.shape[0]) & (ci >= 0) & (ci < r.shape[1])
        return np.clip(ri, 0, r.shape[0] - 1), np.clip(ci, 0, r.shape[1] - 1), ok

    if ortho is not None and ortho.data.ndim == 3:
        ri, ci, ok = lookup(ortho)
        base = np.where(ok[..., None], ortho.data[ri, ci, :3], 200).astype(np.float64)
    else:
        base = np.full((h, w, 3), 200.0)
    ri, ci, ok = lookup(heat)
    v = np.where(ok, np.asarray(heat.data, dtype=np.float64)[ri, ci], np.nan)
    m = np.isfinite(v)
    out = base.copy()
    out[m] = (1 - alpha) * base[m] + alpha * score_colormap(v[m])
    out[~m] = hatch(base, ~m)
    map_img = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))
    d = ImageDraw.Draw(map_img)

    def to_px(x: float, y: float) -> tuple[float, float]:
        return (x - bb.xmin) / px_m, (bb.ymax - y) / px_m

    def poly(obj: SceneObject, outline: tuple[int, int, int], width: int = 2) -> None:
        pts = [to_px(float(px), float(py)) for px, py in obj.footprint_xy()]
        d.polygon(pts, outline=outline, width=width)

    f = font(14)
    size = map_img.size
    if initial is not None:
        poly(initial, (255, 255, 255), 3)
        cx, cy = to_px(initial.x, initial.y)
        lab = "initial" + (f" ({initial_score:.1f})" if initial_score is not None else "")
        _clamped_text(d, (cx, cy), lab, size, (255, 255, 255), f)
    # Meilleure position dans le secteur ajoutée en fin de liste (aucune dans le top N)
    extra = (
        best[-1]
        if best and best[-1].in_sector and not any(b.in_sector for b in best[:-1])
        else None
    )
    for k, b in enumerate(best, 1):
        sector_best = b is extra
        colr = (255, 0, 255) if sector_best else (0, 255, 255)
        if template is not None:
            poly(template.moved_to(b.x, b.y, base_z=0.0), colr, 2)
        cx, cy = to_px(b.x, b.y)
        sc = b.validated_score if b.validated_score is not None else b.score
        lab = f"S ({sc:.1f})" if sector_best else f"{k} ({sc:.1f})"
        _clamped_text(d, (cx, cy), lab, size, colr, f)
    for vp in viewpoints:
        cx, cy = to_px(vp.x, vp.y)
        d.polygon(
            [(cx, cy - 9), (cx - 8, cy + 6), (cx + 8, cy + 6)],
            fill=(40, 90, 255),
            outline=(255, 255, 255),
        )
        _clamped_text(d, (cx, cy + 4), vp.label or vp.id, size, (255, 255, 255), f)

    # Légende + marges
    lw = 110
    mt = 26 if title else 6
    mb = 24 + 13 * len(attributions)
    img = Image.new("RGB", (w + lw + 10, h + mt + mb), (255, 255, 255))
    img.paste(map_img, (0, mt))
    d = ImageDraw.Draw(img)
    if title:
        d.text((4, 4), title, fill=(0, 0, 0), font=font(14))
    bar_h = min(300, h - 60)
    x0, y0 = w + 14, mt + 20
    grad = score_colormap(np.linspace(100.0, 0.0, bar_h))[:, None, :].repeat(20, axis=1)
    img.paste(Image.fromarray(grad.astype(np.uint8)), (x0, y0))
    d.text((x0 - 4, mt + 2), "score", fill=(0, 0, 0), font=font(12))
    for val in (0, 25, 50, 75, 100):
        y = y0 + (100 - val) / 100 * (bar_h - 1)
        d.line([(x0 + 20, y), (x0 + 25, y)], fill=(0, 0, 0))
        d.text((x0 + 28, y - 7), str(val), fill=(0, 0, 0), font=font(12))
    ye = y0 + bar_h + 12
    sw = np.full((16, 24, 3), 200.0)
    sw_img = hatch(sw, np.ones((16, 24), bool)).reshape(16, 24, 3)
    img.paste(Image.fromarray(sw_img.astype(np.uint8)), (x0, ye))
    d.text((x0 + 28, ye), "exclu", fill=(0, 0, 0), font=font(12))
    d.text((x0, ye + 22), "0 = invisible", fill=(0, 0, 0), font=font(10))
    d.text((x0, ye + 34), "ou hors secteur", fill=(0, 0, 0), font=font(10))
    d.text((x0, ye + 50), "1-5 : top 5", fill=(0, 150, 150), font=font(10))
    d.text((x0, ye + 62), "S : meilleure", fill=(200, 0, 200), font=font(10))
    d.text((x0, ye + 74), "dans le secteur", fill=(200, 0, 200), font=font(10))
    # barre d'échelle
    sb = 10 ** math.floor(math.log10(bb.width / 4))
    sb_px = sb / px_m
    d.line([(10, mt + h - 12), (10 + sb_px, mt + h - 12)], fill=(255, 255, 255), width=4)
    d.text(
        (12, mt + h - 30),
        f"{sb:g} m",
        fill=(255, 255, 255),
        font=font(12),
        stroke_width=2,
        stroke_fill=(0, 0, 0),
    )
    _footer(d, mt + h + 6, attributions)
    return img
