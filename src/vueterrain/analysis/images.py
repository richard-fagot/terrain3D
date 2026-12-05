"""Images des résultats (pillow) : vues humaines (avant / après / objets surlignés), heatmap.

Conventions : panorama colonne 0 = azimut `spec.az_start_deg`, ligne 0 = élévation max.
Toutes les images portent les attributions en pied (et dans les métadonnées PNG).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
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


def save_png(
    img: Image.Image,
    path: str | Path,
    attributions: Sequence[str] = (),
    extra: Mapping[str, str] | None = None,
) -> Path:
    """PNG avec attributions dans les métadonnées (tEXt « Copyright ») et `extra` (iTXt)."""
    p = Path(path)
    info = PngInfo()
    info.add_text("Software", "VueTerrain")
    if attributions:
        info.add_text("Copyright", " ; ".join(attributions))
    for k, v in (extra or {}).items():
        info.add_itxt(k, v)
    img.save(p, pnginfo=info)
    return p


def _footer(draw: ImageDraw.ImageDraw, y0: int, lines: Sequence[str], x0: int = 4) -> None:
    f = font(11)
    for i, line in enumerate(lines):
        draw.text((x0, y0 + 13 * i), line, fill=(70, 70, 70), font=f)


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


# ---------------------------------------------------------------------- vue humaine
VIEW_BAND_BG = (246, 246, 244)
VIEW_TICK_STEPS = (1.0, 2.0, 5.0, 10.0, 15.0, 30.0, 45.0, 90.0)


def _tick_step(px_per_deg: float, min_px: float = 70.0) -> float:
    for st in VIEW_TICK_STEPS:
        if st * px_per_deg >= min_px:
            return st
    return VIEW_TICK_STEPS[-1]


def object_boxes(
    after: PanoramaBuffers, objects: Sequence[SceneObject]
) -> list[tuple[str, tuple[int, int, int, int]]]:
    """Boîtes (col0, ligne0, col1, ligne1) des parties visibles de chaque objet (sans wrap)."""
    out = []
    for i, obj in enumerate(objects):
        m = after.object_mask(i)
        if not m.any():
            continue
        rows, cols = np.nonzero(m)
        out.append(
            (
                obj.name or obj.id,
                (int(np.min(cols)), int(np.min(rows)), int(np.max(cols)), int(np.max(rows))),
            )
        )
    return out


VIEW_BAND_REF_WIDTH = 1100  # px : largeur d'affichage typique (UI, rapport)


def human_view_image(
    buf: PanoramaBuffers,
    title: str = "",
    attributions: Sequence[str] = (),
    color: U8 | None = None,
    boxes: Sequence[tuple[str, tuple[int, int, int, int]]] = (),
) -> Image.Image:
    """Vue humaine (ADR 0011) : rendu pleine largeur, sans marge ni axe au-dessus ; bandeau
    discret en bas (graduations d'azimut, lettres N/NE/…, titre court, attributions).

    `color` remplace `buf.color` (ex. image de différence) ; `boxes` : cadres rouges libellés.
    """
    src = buf.color if color is None else color
    if src is None:
        raise ValueError("Vue sans couleur")
    spec = buf.spec
    h, w = src.shape[:2]
    # bandeau proportionnel à la largeur au-delà de VIEW_BAND_REF_WIDTH : l'image est réduite
    # à l'affichage (UI, rapport) et le texte doit y rester lisible
    scale = max(1.0, w / VIEW_BAND_REF_WIDTH)

    def sz(v: float) -> int:
        return int(round(v * scale))

    f_lab, f_small = font(sz(13)), font(sz(11))
    band = sz(46) + (sz(16) if title else 0) + sz(13) * len(attributions) + sz(2)
    img = Image.new("RGB", (w, h + band), VIEW_BAND_BG)
    img.paste(Image.fromarray(src), (0, 0))
    d = ImageDraw.Draw(img)
    for name, (c0, r0, c1, r1) in boxes:
        box = (c0 - 6, r0 - 6, c1 + 6, r1 + 6)
        d.rectangle(box, outline=(255, 0, 0), width=2)
        # libellé borné dans l'image (cadre touchant le bord gauche ou droit)
        tw = d.textlength(name, font=f_lab) + 4  # + contour (stroke_width=2 de chaque côté)
        xt = max(min(box[0], w - tw - 2), 2)
        d.text(
            (xt, max(box[1] - sz(17), 2)),
            name,
            fill=(255, 255, 255),
            font=f_lab,
            stroke_width=2,
            stroke_fill=(160, 0, 0),
        )
    # Repère discret de l'horizontale (0°) sur les deux bords
    y0 = (spec.el_max_deg / spec.el_res_deg) if spec.el_max_deg > 0 else None
    if y0 is not None and 0 <= y0 <= h:
        for xa, xb in ((0, 10), (w - 11, w - 1)):
            d.line([(xa, y0), (xb, y0)], fill=(255, 255, 255), width=1)
    # Graduations d'azimut
    ppd = 1.0 / spec.az_res_deg
    step = _tick_step(ppd)
    minor = step / 5.0 if step / 5.0 * ppd >= 8 else step
    a0 = spec.az_start_deg
    a1 = a0 + spec.az_span_deg
    k = math.ceil(a0 / minor - 1e-9)
    while k * minor <= a1 + 1e-9:
        a = k * minor
        x = (a - a0) * ppd
        k += 1
        if x < 0 or x > w:
            continue
        a360 = int(round(a)) % 360
        is_major = abs(a / step - round(a / step)) < 1e-6
        card: str | None = AZ_NAMES.get(a360) if abs(a - round(a)) < 1e-6 else None
        tick = sz(9) if is_major else sz(4)
        d.line([(x, h), (x, h + tick)], fill=(90, 90, 90), width=max(1, sz(1)))
        if is_major or card:
            label = f"{a360}°"
            tw = d.textlength(label, font=f_small)
            if x - tw / 2 >= 2 and x + tw / 2 <= w - 2:  # pas de libellé tronqué au bord
                d.text((x - tw / 2, h + sz(11)), label, fill=(60, 60, 60), font=f_small)
            if card:
                tw = d.textlength(card, font=f_lab)
                xt = min(max(x - tw / 2, 2), w - tw - 2)
                d.text((xt, h + sz(25)), card, fill=(170, 20, 20), font=f_lab)
    y = h + sz(44)
    if title:
        d.text((sz(6), y), title, fill=(30, 30, 30), font=f_lab)
        y += sz(16)
    for line in attributions:
        d.text((sz(6), y), line, fill=(90, 90, 90), font=f_small)
        y += sz(13)
    return img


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
