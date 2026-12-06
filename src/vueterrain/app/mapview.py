"""Construction des cartes folium de l'application (aucune dépendance à `streamlit`).

* Fonds de carte : URL, couche, format, style et TileMatrixSet du WMTS Géoplateforme lus dans
  `data/sources.json` (clés `needs.basemap` et `needs.ortho.wmts`), jamais codés en dur ; OSM
  depuis `needs.basemap.alt`.
* La carte de base (fond + outil rectangle) est statique : tout le contenu dynamique (zone,
  points de vue, cônes, objets, heatmap) est un `FeatureGroup` ajouté sans recharger la carte.
"""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass
from typing import Any

import folium
import numpy as np
from folium.plugins import Draw
from PIL import Image

from vueterrain import pipeline as pl
from vueterrain.acquisition import Sources, load_sources
from vueterrain.analysis import (
    ATTRIBUTION_COPERNICUS,
    ATTRIBUTION_IGN,
    ATTRIBUTION_OSM,
    ATTRIBUTION_PANORAMAX,
    AnalysisResult,
)
from vueterrain.app.maptools import GhostSpec, add_placement_tools
from vueterrain.domain import Bbox, SceneObject, Session

FOOTER_ATTRIBUTIONS = (
    ATTRIBUTION_IGN,
    ATTRIBUTION_OSM,
    ATTRIBUTION_PANORAMAX,
    ATTRIBUTION_COPERNICUS,
)
PLAN_KEY, ORTHO_KEY, OSM_KEY = "plan_ign", "ortho_ign", "osm"


@dataclass(frozen=True, slots=True)
class Basemap:
    key: str
    label: str
    url: str  # gabarit Leaflet {z}/{y}/{x}
    attribution: str
    max_zoom: int = 19


def _wmts_url(base: str, layer: str, style: str, fmt: str, tms: str) -> str:
    return (
        f"{base}?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0&LAYER={layer}&STYLE={style}"
        f"&FORMAT={fmt}&TILEMATRIXSET={tms}&TILEMATRIX={{z}}&TILEROW={{y}}&TILECOL={{x}}"
    )


def load_basemaps(sources: Sources | None = None) -> dict[str, Basemap]:
    """Plan IGN, ortho IGN et OSM d'après `data/sources.json`."""
    src = sources or load_sources()
    bm = src.need("basemap").raw
    orth = src.need("ortho").raw["wmts"]
    plan_tms = bm["tilematrixset"]
    ortho_tms = orth["tilematrixsets"][0]
    out = {
        PLAN_KEY: Basemap(
            PLAN_KEY,
            "Plan IGN",
            _wmts_url(bm["url"], bm["layer"], bm["style"], bm["format"], plan_tms),
            bm.get("attribution", ATTRIBUTION_IGN),
        ),
        ORTHO_KEY: Basemap(
            ORTHO_KEY,
            "Satellite (photo aérienne IGN)",
            _wmts_url(orth["url"], orth["layer"], orth["styles"][0], orth["formats"][0], ortho_tms),
            ATTRIBUTION_IGN,
        ),
    }
    alt = bm.get("alt")
    if alt:
        out[OSM_KEY] = Basemap(
            OSM_KEY, "OpenStreetMap", alt["url"], alt.get("attribution", ATTRIBUTION_OSM), 19
        )
    return out


MAP_MAX_ZOOM = 22  # au-delà du zoom natif (19) : tuiles agrandies (≈ 3 cm/pixel), placement fin


def build_base_map(
    basemap: Basemap | dict[str, Basemap],
    center: tuple[float, float],
    zoom: int,
    *,
    selected: str | None = None,
    draw: bool = True,
) -> folium.Map:
    """Carte Leaflet avec ses fonds (attribution visible) et l'outil rectangle.

    `basemap` : un fond unique, ou tous les fonds ; dans ce cas un sélecteur de fond est placé sur
    la carte et `selected` (clé) est affiché au départ.
    """
    bms = basemap if isinstance(basemap, dict) else {basemap.key: basemap}
    first = selected if selected in bms else next(iter(bms))
    ordered = [bms[first]] + [b for k, b in bms.items() if k != first]
    m = folium.Map(
        location=list(center),
        zoom_start=zoom,
        tiles=None,
        control_scale=True,
        max_zoom=MAP_MAX_ZOOM,
    )
    for i, bm in enumerate(ordered):
        folium.TileLayer(
            tiles=bm.url,
            attr=bm.attribution,
            name=bm.label,
            max_native_zoom=bm.max_zoom,
            max_zoom=MAP_MAX_ZOOM,
            overlay=False,
            show=i == 0,
        ).add_to(m)
    add_placement_tools(m)
    if len(ordered) > 1:
        folium.LayerControl(position="topright", collapsed=False).add_to(m)
    if draw:
        Draw(
            export=False,
            draw_options={
                "polyline": False,
                "polygon": False,
                "circle": False,
                "marker": False,
                "circlemarker": False,
                "rectangle": {"shapeOptions": {"color": "#3388ff", "weight": 2}},
            },
            edit_options={"edit": False},
        ).add_to(m)
    return m


def png_data_url(rgba: np.ndarray) -> str:
    buf = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def cone_radius_m(bbox: Bbox | None) -> float:
    """Rayon d'affichage des cônes de secteur : ≈ 80 % du plus grand côté de la zone."""
    return 0.8 * max(bbox.width, bbox.height) if bbox else 100.0


def build_overlays(
    session: Session,
    *,
    bbox_ok: bool = True,
    result: AnalysisResult | None = None,
    show_heatmap: bool = True,
    heatmap_opacity: float = 0.6,
    heatmap_overlay: pl.HeatmapOverlay | None = None,
    zone_tooltip: bool = True,
    ghost: SceneObject | None = None,
) -> folium.FeatureGroup:
    """Calques dynamiques : zone, points de vue + cônes, objets, heatmap + top 5.

    `zone_tooltip=False` (modes de pose) : la zone n'affiche pas de bulle au survol et laisse
    passer les clics. `ghost` : objet dont l'aperçu transparent suit la souris (clic = pose).
    """
    fg = folium.FeatureGroup(name="VueTerrain", overlay=True)
    GhostSpec(ghost).add_to(fg)
    bbox = session.bbox
    if bbox is not None:
        s, w, n, e = pl.bbox_to_wgs84(bbox)
        color = "#2e8b57" if bbox_ok else "#d62728"
        tip = f"Zone {bbox.width:.0f} × {bbox.height:.0f} m" + (
            "" if bbox_ok else " (au-delà de la limite)"
        )
        folium.Rectangle(
            [[s, w], [n, e]],
            color=color,
            weight=2,
            fill=True,
            fill_opacity=0.05,
            tooltip=tip if zone_tooltip else None,
            interactive=zone_tooltip,
        ).add_to(fg)
    radius = cone_radius_m(bbox)
    for v in session.viewpoints:
        lat, lon = pl.l93_to_wgs84(v.x, v.y)
        folium.Marker(
            [lat, lon],
            tooltip=f"{v.id} – œil {v.eye_height:g} m",
            icon=folium.Icon(color="blue", icon="eye", prefix="fa"),
        ).add_to(fg)
        for sec in v.sectors:
            folium.Polygon(
                pl.sector_polygon(v.x, v.y, sec.az_start, sec.az_end, radius),
                color="#e69f00",
                weight=1,
                fill=True,
                fill_opacity=0.25,
                tooltip=f"{v.id} : secteur {sec.az_start:g}–{sec.az_end:g}° (nord L93)",
            ).add_to(fg)
    for o in session.objects:
        fp = o.footprint_xy()
        folium.Polygon(
            [pl.l93_to_wgs84(float(px), float(py)) for px, py in fp],
            color=o.color,
            weight=2,
            fill=True,
            fill_color=o.color,
            fill_opacity=0.7,
            tooltip=f"{o.id} ({o.name or o.shape.value})",
        ).add_to(fg)
    if result is not None and result.heatmap is not None and show_heatmap:
        ov = heatmap_overlay or pl.heatmap_overlay_wgs84(result.heatmap.raster)
        s, w, n, e = ov.bounds
        folium.raster_layers.ImageOverlay(
            image=png_data_url(ov.rgba),
            bounds=[[s, w], [n, e]],
            opacity=heatmap_opacity,
            name="Carte de chaleur",
            zindex=5,
        ).add_to(fg)
        for m in pl.heatmap_markers(result.heatmap.best):
            lat, lon = pl.l93_to_wgs84(m.candidate.x, m.candidate.y)
            icon: folium.Icon | folium.DivIcon
            if m.is_sector_best:
                icon = folium.Icon(color="green", icon="star", prefix="fa")
            else:
                icon = folium.DivIcon(
                    html=f'<div style="background:#fff;border:2px solid #111;border-radius:50%;'
                    f'width:22px;height:22px;text-align:center;font:bold 13px/18px sans-serif;">'
                    f"{m.rank}</div>",
                    icon_size=(22, 22),
                    icon_anchor=(11, 11),
                )
            folium.Marker([lat, lon], tooltip=m.label, icon=icon).add_to(fg)
    return fg


def drawn_bbox(drawings: list[dict[str, Any]] | None) -> Bbox | None:
    """Dernier rectangle de `all_drawings` (GeoJSON lon/lat) -> Bbox Lambert-93."""
    for feat in reversed(drawings or []):
        geom = (feat or {}).get("geometry") or {}
        if geom.get("type") != "Polygon":
            continue
        ring = geom["coordinates"][0]
        lons = [p[0] for p in ring]
        lats = [p[1] for p in ring]
        if max(lons) > min(lons) and max(lats) > min(lats):
            return pl.bbox_to_l93(min(lons), min(lats), max(lons), max(lats), "EPSG:4326")
    return None


def object_label(o: SceneObject) -> str:
    dims = f"Ø{2 * o.radius:g}" if o.radius else f"{o.width:g}×{o.depth:g}"
    return f"{o.id} : {dims}×{o.height:g} m, rot. {o.rotation_deg:g}°"
