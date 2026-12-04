"""Rapport HTML autonome de l'analyse (images en base64 ou liens relatifs)."""

from __future__ import annotations

import base64
import html
import io
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image

from vueterrain.analysis.attributions import ALL_ATTRIBUTIONS, LICENSE_URLS

if TYPE_CHECKING:
    from vueterrain.analysis.run import AnalysisResult

CSS = """
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:24px;color:#222;
max-width:1500px}
h1{font-size:1.6em}h2{border-bottom:2px solid #ccd;padding-bottom:4px;margin-top:2em}
table{border-collapse:collapse;margin:8px 0;font-size:.92em}
th,td{border:1px solid #ccd;padding:4px 8px;text-align:right}
th{background:#eef}td.l,th.l{text-align:left}
img{max-width:100%;border:1px solid #ccc;margin:6px 0}
.warn{background:#fff4e0;border-left:4px solid #e90;padding:6px 10px;margin:4px 0}
.note{background:#eef6ff;border-left:4px solid #48c;padding:6px 10px;margin:4px 0}
.small{font-size:.85em;color:#555}figure{margin:12px 0}figcaption{font-size:.9em;color:#444}
"""


def _esc(x: object) -> str:
    return html.escape(str(x), quote=True)


def _img(path: Path, base: Path, embed: bool, alt: str) -> str:
    if not path.exists():
        return f"<p class='warn'>Image manquante : {_esc(path.name)}</p>"
    if not embed:
        try:
            rel = path.relative_to(base)
        except ValueError:
            rel = path
        return f"<img src='{_esc(rel.as_posix())}' alt='{_esc(alt)}'>"
    with Image.open(path) as im:
        buf = io.BytesIO()
        im.convert("RGB").save(buf, format="JPEG", quality=85)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"<img src='data:image/jpeg;base64,{b64}' alt='{_esc(alt)}'>"


def _fmt(v: float, nd: int = 2) -> str:
    return "–" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:.{nd}f}"


def _figure(res: AnalysisResult, key: str, caption: str, base: Path, embed: bool) -> str:
    p = res.files.get(key)
    if p is None:
        return ""
    return (
        f"<figure>{_img(p, base, embed, caption)}<figcaption>{_esc(caption)}</figcaption></figure>"
    )


def render_report(res: AnalysisResult, base: Path, embed_images: bool = True) -> str:
    """HTML complet du rapport (chaîne)."""
    parts: list[str] = []
    a = parts.append
    a("<!DOCTYPE html><html lang='fr'><head><meta charset='utf-8'>")
    a("<title>VueTerrain – rapport d'impact visuel</title>")
    a(f"<style>{CSS}</style></head><body>")
    a("<h1>VueTerrain – rapport d'impact visuel</h1>")
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    a(
        f"<p class='small'>Généré le {now}. Coordonnées Lambert-93 (EPSG:2154), altitudes "
        "NGF-IGN69 ; azimut en degrés depuis le nord, sens horaire.</p>"
    )

    # Avertissements
    if res.warnings or res.notes:
        a("<h2>Avertissements</h2>")
        for w in res.warnings:
            a(f"<div class='warn'>{_esc(w)}</div>")
        for n in res.notes:
            a(f"<div class='note'>{_esc(n)}</div>")

    # Points de vue et objets
    a(
        "<h2>Points de vue et objets</h2><table><tr><th class='l'>Point de vue</th><th>X</th>"
        "<th>Y</th><th>Sol (m)</th><th>Œil (m)</th><th class='l'>Secteurs</th><th>Poids</th></tr>"
    )
    for v in res.viewpoints:
        sect = ", ".join(f"{s.az_start:g}°–{s.az_end:g}° (±{s.falloff_deg:g}°)" for s in v.sectors)
        a(
            f"<tr><td class='l'>{_esc(v.label or v.id)}</td><td>{v.x:.1f}</td><td>{v.y:.1f}</td>"
            f"<td>{_fmt(v.ground_z or 0.0)}</td><td>{_fmt(v.eye_z)}</td>"
            f"<td class='l'>{_esc(sect or 'toutes directions')}</td><td>{v.weight:g}</td></tr>"
        )
    a(
        "</table><table><tr><th class='l'>Objet</th><th class='l'>Forme</th><th>X</th><th>Y</th>"
        "<th>Base (m)</th><th>Dimensions (m)</th><th>Rotation</th></tr>"
    )
    for o in res.objects:
        dims = (
            f"r {o.radius:g} × h {o.height:g}"
            if o.shape.value == "cylinder"
            else f"{o.width:g} × {o.depth:g} × {o.height:g}"
        )
        a(
            f"<tr><td class='l'>{_esc(o.name or o.id)}</td><td class='l'>{_esc(o.shape.value)}</td>"
            f"<td>{o.x:.1f}</td><td>{o.y:.1f}</td><td>{_fmt(o.base_z or 0.0)}</td>"
            f"<td>{_esc(dims)}</td><td>{o.rotation_deg:g}°</td></tr>"
        )
    a("</table>")

    # Métriques
    a("<h2>Métriques par objet et par point de vue</h2>")
    a(
        "<table><tr><th class='l'>Objet</th><th class='l'>PV</th><th>Visible</th>"
        "<th>Angle solide (sr)</th><th>Δaz (°)</th><th>Δél (°)</th><th>Paysage masqué (%)</th>"
        "<th>Horizon masqué (%)</th><th>Poids secteur</th><th>Score (0–100)</th></tr>"
    )
    for m in res.metrics:
        a(
            f"<tr><td class='l'>{_esc(m.object_id)}</td><td class='l'>{_esc(m.viewpoint_id)}</td>"
            f"<td>{'oui' if m.visible else 'non'}</td><td>{m.solid_angle_sr:.5f}</td>"
            f"<td>{m.az_extent_deg:.1f}</td><td>{m.el_extent_deg:.1f}</td>"
            f"<td>{100 * m.landscape_masked_frac:.3f}</td>"
            f"<td>{100 * m.horizon_masked_frac:.2f}</td>"
            f"<td>{m.sector_weight_mean:.2f}</td><td><b>{m.score:.1f}</b></td></tr>"
        )
    a("</table>")
    p = res.params
    a(
        f"<p class='small'>Score (ADR 0004) = 100·(w_l·C_l + w_h·C_h + w_s·C_s)/(w_l+w_h+w_s), "
        f"w_l={p.w_landscape:g}, w_h={p.w_horizon:g}, w_s={p.w_solid_angle:g} ; saturations "
        f"Ω_sat={p.solid_angle_saturation_sr:g} sr, H_sat={p.horizon_saturation_deg:g}° ; "
        f"paysage = profondeur > {p.landscape_depth_m:g} m ou ciel/relief lointain.</p>"
    )

    # Panoramas
    for vid in res.per_viewpoint:
        a(f"<h2>Panoramas – point de vue {_esc(vid)}</h2>")
        for key, cap in (
            ("panorama_avant", "Référence (sans objet)"),
            ("panorama_apres", "Avec objets"),
            ("panorama_diff", "Différence : objets surlignés"),
            ("panorama_secteur", "Zoom ×3 sur le secteur d'intérêt (relief lointain)"),
        ):
            a(_figure(res, f"{key}:{vid}", cap, base, embed_images))
        a("<h3>Horizon lointain</h3>")
        a(_figure(res, f"horizon_png:{vid}", "Profil d'horizon (relief nu)", base, embed_images))
        hz = res.per_viewpoint[vid].horizon
        if hz is not None:
            a(
                "<table><tr><th>Secteur (°)</th><th>Élév. max (°)</th><th>Azimut (°)</th>"
                "<th>Distance de crête (km)</th></tr>"
            )
            for a0 in range(0, 360, 30):
                sel = (hz.azimuths_deg >= a0) & (hz.azimuths_deg < a0 + 30)
                if not sel.any():
                    continue
                i = int(np.argmax(hz.elevations_deg[sel]))
                a(
                    f"<tr><td>{a0}–{a0 + 30}</td><td>{hz.elevations_deg[sel][i]:.2f}</td>"
                    f"<td>{hz.azimuths_deg[sel][i]:.1f}</td>"
                    f"<td>{hz.distances_m[sel][i] / 1000:.1f}</td></tr>"
                )
            a("</table>")
            csv = res.files.get(f"horizon_csv:{vid}")
            if csv is not None:
                a(f"<p class='small'>CSV : {_esc(csv.name)}</p>")

    # Heatmap
    if res.heatmap is not None and res.heatmap_object is not None:
        hm, o = res.heatmap, res.heatmap_object
        a(f"<h2>Carte de chaleur – {_esc(o.name or o.id)}</h2>")
        a(
            _figure(
                res,
                f"heatmap_png:{o.id}",
                "Score estimé par position (plus bas = moins gênant)",
                base,
                embed_images,
            )
        )
        a(
            f"<p>Position initiale ({o.x:.1f}, {o.y:.1f}) : score "
            f"<b>{_fmt(res.heatmap_initial_score or 0.0, 1)}</b>. Exclusions : "
            + _esc(", ".join(f"{k} {v}" for k, v in hm.excluded_reasons.items()) or "aucune")
            + ".</p>"
        )
        a(
            "<table><tr><th>Rang</th><th>X</th><th>Y</th><th>Score estimé</th>"
            "<th>Score validé (rendu exact)</th><th>Gain / initial</th></tr>"
        )
        for k, b in enumerate(hm.best, 1):
            sc = b.validated_score if b.validated_score is not None else b.score
            gain = (res.heatmap_initial_score or 0.0) - sc
            a(
                f"<tr><td>{k}</td><td>{b.x:.1f}</td><td>{b.y:.1f}</td><td>{b.score:.2f}</td>"
                f"<td><b>{_fmt(b.validated_score or 0.0)}</b></td><td>{gain:+.1f}</td></tr>"
            )
        a("</table>")
        tif = res.files.get(f"heatmap_tif:{o.id}")
        if tif is not None:
            a(f"<p class='small'>GeoTIFF : {_esc(tif.name)} (EPSG:2154, NaN = exclu).</p>")

    # Panoramax
    a("<h2>Contrôle Panoramax</h2>")
    if not res.panoramax:
        a("<p>Aucune photo 360° de contrôle (cas normal).</p>")
    for c in res.panoramax:
        a(
            f"<p>Photo {_esc(c.photo_id)} à {c.photo_distance_m / 1000:.2f} km du PV "
            f"{_esc(c.viewpoint_id)} ({c.photo_x:.0f}, {c.photo_y:.0f}), cap {c.heading_deg:.1f}°, "
            f"{_esc(c.datetime or '')} – {_esc(c.producer or '')} – licence {_esc(c.license)}. "
            f"{_esc(c.attribution)}</p>"
        )
        for n in c.notes:
            a(f"<div class='note'>{_esc(n)}</div>")
        a(
            _figure(
                res,
                f"panoramax:{c.viewpoint_id}",
                "Ligne d'horizon calculée (rouge) depuis la position de la photo",
                base,
                embed_images,
            )
        )

    # Sources
    a(
        "<h2>Sources, précision et replis</h2><table><tr><th class='l'>Couche</th>"
        "<th class='l'>Source</th><th class='l'>Couche source</th><th>Résolution (m)</th>"
        "<th>Repli</th><th>Nodata (%)</th><th class='l'>Licence</th><th class='l'>Notes</th></tr>"
    )
    for role, pv in res.provenance:
        a(
            f"<tr><td class='l'>{_esc(role)}</td><td class='l'>{_esc(pv.source)}</td>"
            f"<td class='l'>{_esc(pv.layer)}</td><td>{pv.resolution:g}</td>"
            f"<td>{'oui' if pv.fallback_used else 'non'}</td>"
            f"<td>{100 * pv.nodata_fraction:.2f}</td>"
            f"<td class='l'>{_esc(pv.attribution)} – {_esc(pv.license)}</td>"
            f"<td class='l small'>{_esc(' ; '.join(pv.notes))}</td></tr>"
        )
    a("</table>")

    # Temps
    if res.timings:
        a("<h2>Temps de calcul</h2><table><tr><th class='l'>Étape</th><th>s</th></tr>")
        for step, sec in res.timings.items():
            a(f"<tr><td class='l'>{_esc(step)}</td><td>{sec:.2f}</td></tr>")
        a("</table>")

    # Attributions
    a("<h2>Attributions et licences</h2><ul>")
    for att in ALL_ATTRIBUTIONS:
        url = LICENSE_URLS.get(att, "")
        a(f"<li>{_esc(att)} – <a href='{_esc(url)}'>{_esc(url)}</a></li>")
    a(
        "</ul><p class='small'>Données IGN (LiDAR HD, RGE ALTI, BD ORTHO) sous Licence Ouverte "
        "Etalab 2.0 ; fonds de carte © contributeurs OpenStreetMap (ODbL) ; photos Panoramax "
        "sous CC-BY-SA 4.0 (auteur indiqué) ; Copernicus DEM GLO-30 © DLR e.V. 2010-2014 et © "
        "Airbus Defence and Space GmbH 2014-2018, fourni sous licence de l'Union européenne.</p>"
    )
    a("</body></html>")
    return "\n".join(x for x in parts if x)


def write_report(res: AnalysisResult, path: str | Path, embed_images: bool = True) -> Path:
    """Écrit `rapport.html` ; `embed_images` = images en base64 (fichier autonome)."""
    p = Path(path)
    p.write_text(render_report(res, p.parent, embed_images), encoding="utf-8")
    return p
