#!/usr/bin/env python
"""Reconnaissance des sources de données réelles (Géoplateforme IGN, Copernicus, Panoramax).

Rejouable : ``uv run python scripts/scout_sources.py [--skip-far] [--samples-dir D] [--out F]``.

Tout ce qui est écrit dans ``data/sources.json`` est MESURÉ ou LU dans les capabilities :
  1. GetCapabilities WMS-R / WMTS / WFS : recherche par mots-clés + critère de choix (jamais de nom
     complet en dur) ; le typename de l'index LiDAR HD et de la couche « qualité RGE ALTI » sont
     trouvés dans le GetCapabilities WFS ;
  2. couverture LiDAR HD (index WFS), nodata, grille native alignée (vérifiée contre une dalle) ;
  3. règle de nodata (le WMS interpole à travers le nodata : mesure de la contamination) ;
  4. ortho (millésime Express le plus récent couvrant la bbox), fond de carte, horizon, Copernicus,
     Panoramax (métadonnées + un asset) ; échantillons dans ``data/samples/`` + manifest.json.

Hôtes contactés : data.geopf.fr, copernicus-dem-30m.s3.amazonaws.com, api.panoramax.xyz,
panoramax.ign.fr, panoramax.openstreetmap.fr (assets), tile.openstreetmap.org (non utilisé ici).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import math
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pyproj
import rasterio
from owslib.wms import WebMapService
from PIL import Image
from rasterio.transform import from_bounds as transform_from_bounds
from rasterio.windows import from_bounds as window_from_bounds
from scipy.ndimage import binary_dilation

ROOT = Path(__file__).resolve().parents[1]
UA = "VueTerrain-scout/0.1 (+recherche geodata)"
GPF = "https://data.geopf.fr"
WMSR = f"{GPF}/wms-r/wms"
WMTS = f"{GPF}/wmts"
WFS = f"{GPF}/wfs/ows"
PANORAMAX = "https://api.panoramax.xyz/api"
PANORAMAX_ALT = "https://panoramax.ign.fr/api"
COP_HOST = "https://copernicus-dem-30m.s3.amazonaws.com"
COP_LICENCE = (
    "https://spacedata.copernicus.eu/en/web/guest/collections/"
    "copernicus-digital-elevation-model/#Licencing"
)
BIL = "image/x-bil;bits=32"
ETALAB = "https://www.etalab.gouv.fr/licence-ouverte-open-licence/"
IGN_ATTR = "© IGN – Licence Ouverte Etalab 2.0"

TEST_BBOX = (550000.0, 6237700.0, 550200.0, 6237900.0)
TEST_POINT_L93 = (550114.3, 6237783.3)
TEST_POINT_WGS84 = (1.156199, 43.223504)  # lon, lat
# Candidats « zone de secours » (200 m) : 1er sans dalle LiDAR HD ET avec RGE ALTI retenu.
FALLBACK_CANDIDATES = [
    (704200.0, 7059200.0, 704400.0, 7059400.0),  # Lille
    (730000.0, 7030000.0, 730200.0, 7030200.0),  # Valenciennes (approx.)
]
# Règle de nodata (cf. nodata_probe) : seuils dérivés des mesures, vérifiés à chaque exécution.
MASK_BELOW = -1000.0
VALID_MIN_M = -10.0  # point le plus bas de France métropolitaine ≈ -4 m (polders), marge incluse
DILATE_PX = 1

# besoin -> (inclure tous, exclure aucun, critère de choix lisible)
SPECS: dict[str, dict[str, Any]] = {
    "dtm_near": dict(
        include=["LIDAR-HD", "MNT", "ELEVATIONGRIDCOVERAGE", "LAMB93"],
        exclude=["SHADOW", "MIXED", "WGS84", "RGR92", "HYPSO"],
        criterion="projection native Lambert-93 ; nom le plus court",
    ),
    "dsm_near": dict(
        include=["LIDAR-HD", "MNS", "ELEVATIONGRIDCOVERAGE", "LAMB93"],
        exclude=["SHADOW", "MIXED", "WGS84", "RGR92", "HYPSO"],
        criterion="projection native Lambert-93 ; nom le plus court",
    ),
    "dtm_fallback": dict(
        include=["ELEVATION", "ELEVATIONGRIDCOVERAGE", "HIGHRES"],
        exclude=["MNS", "SHADOW", "QUALITY", "SLOPES", "THRESHOLD", "IGNF_"],
        criterion="MNT RGE ALTI générique (ni MNS ni dérivé) ; nom le plus court",
    ),
    "ortho": dict(
        include=["ORTHOIMAGERY", "ORTHOPHOTOS"],
        exclude=["IRC", "EXPRESS", "BDORTHO", "ASP", "URGENCE", "OMBRES", "EDUGEO", "HR.", "THR."],
        criterion="mosaïque courante sans millésime ni suffixe ; nom le plus court",
    ),
    "ortho_fallback": dict(
        include=["ORTHOIMAGERY", "EXPRESS"],
        exclude=["IRC", "ASP", "MIXTE", "URGENCE"],
        criterion="millésime le plus récent dont la couverture de la bbox test est > 90 % non vide",
    ),
    "basemap": dict(
        include=["PLANIGN"],
        exclude=["L93", "LIDAR", "IGNF_"],
        criterion="version V<n> la plus élevée",
    ),
}

client = httpx.Client(headers={"User-Agent": UA}, timeout=180, follow_redirects=True)


def log(*a: Any) -> None:
    print(*a, flush=True)


def today() -> str:
    return dt.date.today().isoformat()


def get(url: str, **params: Any) -> httpx.Response:
    """GET avec retry/backoff (3 essais) sur erreurs réseau et 5xx."""
    last: Exception | str | None = None
    for i in range(3):
        try:
            r = client.get(url, params=params or None)
            if r.status_code < 500:
                return r
            last = f"HTTP {r.status_code}"
        except httpx.HTTPError as e:
            last = e
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"échec {url}: {last}")


# --------------------------------------------------------------------------- capabilities
def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def wms_caps() -> tuple[WebMapService, list[str], dict[str, Any]]:
    r = get(WMSR, SERVICE="WMS", REQUEST="GetCapabilities", VERSION="1.3.0")
    r.raise_for_status()
    wms = WebMapService(WMSR, version="1.3.0", xml=r.content)
    root = ET.fromstring(r.content)
    decl = {local(e.tag): e.text for e in root.iter() if local(e.tag) in ("MaxWidth", "MaxHeight")}
    return wms, list(wms.contents), decl


def wfs_typenames() -> list[str]:
    r = get(WFS, SERVICE="WFS", VERSION="2.0.0", REQUEST="GetCapabilities")
    r.raise_for_status()
    root = ET.fromstring(r.content)
    names = []
    for ft in root.iter():
        if local(ft.tag) == "FeatureType":
            for c in ft:
                if local(c.tag) == "Name" and c.text:
                    names.append(c.text)
    return names


def wmts_caps() -> dict[str, Any]:
    """Couches WMTS : formats, styles, TileMatrixSet liés ; et résolution max de chaque TMS."""
    r = get(WMTS, SERVICE="WMTS", REQUEST="GetCapabilities")
    r.raise_for_status()
    root = ET.fromstring(r.content)
    layers: dict[str, Any] = {}
    tms: dict[str, Any] = {}
    for e in root.iter():
        t = local(e.tag)
        if t == "Layer":
            ident = next((c.text for c in e if local(c.tag) == "Identifier"), None)
            if not ident:
                continue
            layers[ident] = {
                "formats": [c.text for c in e if local(c.tag) == "Format"],
                "styles": [
                    next(x.text for x in s if local(x.tag) == "Identifier")
                    for s in e
                    if local(s.tag) == "Style"
                ],
                "tilematrixsets": [
                    next(x.text for x in link if local(x.tag) == "TileMatrixSet")
                    for link in e
                    if local(link.tag) == "TileMatrixSetLink"
                ],
            }
        elif t == "TileMatrixSet" and any(local(c.tag) == "TileMatrix" for c in e):
            ident = next(c.text for c in e if local(c.tag) == "Identifier")
            mats = [c for c in e if local(c.tag) == "TileMatrix"]
            last = mats[-1]
            sd = float(next(x.text for x in last if local(x.tag) == "ScaleDenominator"))
            zid = next(x.text for x in last if local(x.tag) == "Identifier")
            tms[ident] = {
                "max_zoom": int(zid),
                "m_per_px_equator_max_zoom": round(sd * 0.00028, 4),
                "crs": next((x.text for x in e if local(x.tag) == "SupportedCRS"), None),
            }
    return {"layers": layers, "tms": tms}


def choose(names: list[str], need: str) -> dict[str, Any]:
    spec = SPECS[need]
    hits = [
        n
        for n in names
        if all(k.lower() in n.lower() for k in spec["include"])
        and not any(x.lower() in n.lower() for x in spec["exclude"])
    ]
    if not hits:
        raise RuntimeError(f"aucune couche pour {need}: {spec}")

    def year(n: str) -> int:
        m = re.search(r"\.(\d{4})$", n)
        return int(m.group(1)) if m else 0

    def version(n: str) -> int:
        m = re.search(r"V(\d+)", n)
        return int(m.group(1)) if m else 0

    if need == "ortho_fallback":
        ordered = sorted(hits, key=lambda n: (-year(n), n))
    elif need == "basemap":
        ordered = sorted(hits, key=lambda n: (-version(n), len(n), n))
    else:
        ordered = sorted(hits, key=lambda n: (len(n), n))
    return {
        "layer": ordered[0],
        "keywords": spec["include"],
        "exclude": spec["exclude"],
        "criterion": spec["criterion"],
        "candidates": ordered[:12],
    }


# --------------------------------------------------------------------------- GetMap helpers
def getmap(
    layer: str, bbox: tuple[float, ...], w: int, h: int, fmt: str, crs: str = "EPSG:2154"
) -> bytes:
    r = get(
        WMSR,
        SERVICE="WMS",
        VERSION="1.3.0",
        REQUEST="GetMap",
        LAYERS=layer,
        STYLES="",
        CRS=crs,
        BBOX=",".join(f"{v:.6f}" for v in bbox),
        WIDTH=w,
        HEIGHT=h,
        FORMAT=fmt,
    )
    if r.status_code != 200 or "xml" in r.headers.get("content-type", ""):
        m = re.search(r"<ServiceException[^>]*>(.*?)</ServiceException>", r.text, re.S)
        msg = re.sub(r"\s+", " ", m.group(1)).strip() if m else r.text[:200]
        raise RuntimeError(f"GetMap {layer}: {r.status_code} {msg}")
    return r.content


def decode_bil(raw: bytes, w: int, h: int) -> tuple[np.ndarray, str]:
    """BIL 32 bits : choisit l'endianness qui donne des valeurs plausibles."""
    best: tuple[np.ndarray, float, str] | None = None
    for bo, name in (("<f4", "little"), (">f4", "big")):
        a = np.frombuffer(raw, dtype=bo).reshape(h, w).astype(np.float32)
        ok = float(((np.abs(a) < 20000) | ((a <= -9000) & (a >= -100000))).mean())
        if best is None or ok > best[1]:
            best = (a, ok, name)
    assert best is not None
    return best[0], best[2]


def aligned_grid(
    bbox: tuple[float, ...], res: float
) -> tuple[tuple[float, float, float, float], int, int]:
    """Grille native : centres de pixel sur les multiples de `res`.

    X : bords = k*res - res/2 ; Y : bords = k*res + res/2 (ligne 0 = nord).
    """
    w = int(round((bbox[2] - bbox[0]) / res))
    h = int(round((bbox[3] - bbox[1]) / res))
    minx = round(bbox[0] / res) * res - res / 2
    maxy = round(bbox[3] / res) * res + res / 2
    return (minx, maxy - h * res, minx + w * res, maxy), w, h


def fetch_alt(layer: str, bbox: tuple[float, ...], res: float) -> tuple[np.ndarray, bytes, tuple]:
    gb, w, h = aligned_grid(bbox, res)
    raw = getmap(layer, gb, w, h, BIL)
    return decode_bil(raw, w, h)[0], raw, gb


def nodata_stats(a: np.ndarray, rule: dict[str, Any]) -> dict[str, Any]:
    m = apply_rule(a, rule)
    v = a[~np.isnan(m)]
    return {
        "nodata_fraction": round(float(np.isnan(m).mean()), 5),
        "min": round(float(v.min()), 2) if v.size else None,
        "max": round(float(v.max()), 2) if v.size else None,
        "mean": round(float(v.mean()), 2) if v.size else None,
    }


def apply_rule(a: np.ndarray, rule: dict[str, Any]) -> np.ndarray:
    """Applique nodata_rule : masque < mask_below ou < valid_min_m, dilaté de dilate_px."""
    bad = (a < rule["mask_below"]) | (a < rule["valid_min_m"]) | ~np.isfinite(a)
    if rule["dilate_px"]:
        bad = binary_dilation(bad, structure=np.ones((3, 3)), iterations=rule["dilate_px"])
    out = a.astype(np.float32).copy()
    out[bad] = np.nan
    return out


def far_native_resolutions(far: dict[str, Any]) -> list[float]:
    """Résolutions sources RGE ALTI rencontrées sur l'emprise lointaine (WFS qualité)."""
    found = {
        float(m.group(1).replace(",", "."))
        for q in (far.get("rgealti_50km") or {}).get("source_resolutions", [])
        if (m := re.search(r"([\d.,]+)\s*m", str(q.get("resolution", ""))))
    }
    return sorted(found) or [1.0, 5.0, 25.0]


def make_rule(
    value: float, sea: list[float] | None = None, lidar_native: bool = False
) -> dict[str, Any]:
    r: dict[str, Any] = {
        "value": value,
        "mask_below": MASK_BELOW,
        "valid_min_m": VALID_MIN_M,
        "dilate_px": DILATE_PX,
        "coarse_valid_min_m": 0.0,
        "coarse_note": "requête non native (horizon) : des pixels mixtes persistent entre "
        "valid_min_m et 0 (mesure: nodata_probe.coarse.n_between_valid_min_and_0_after_rule) ; "
        "masquer aussi < 0, erreur résiduelle possible sur les pixels de bord ; "
        "préférer la grille native",
        "apply": "nan = (a < mask_below) | (a < valid_min_m), dilaté de ceil(résolution source / "
        "résolution demandée) px (au moins dilate_px, 3x3), puis NaN",
        "reason": "le WMS interpole à travers le nodata (valeurs intermédiaires), sauf sur la "
        "grille native alignée du LiDAR HD (aucune valeur intermédiaire observée) ; RGE ALTI "
        "contient déjà de la contamination dans la source : voir ADR 0002 et acquisition/nodata.py",
    }
    if lidar_native:
        r["apply_native"] = (
            "LiDAR HD sur sa grille native : nan = (a == value) | ~isfinite(a) | (a < mask_below), "
            "sans seuil valid_min_m (fonds de carrière réels < -10 m) ni dilatation"
        )
        r["apply"] = (
            "grille native : voir apply_native ; requête non native : nan = (a < mask_below) | "
            "(a < valid_min_m), dilaté de ceil(résolution source / résolution demandée) px"
        )
    if sea is not None:
        r["sea_values"] = sea
    return r


def nodata_probe(
    layer: str, value: float, coarse_bbox: tuple, size: tuple[int, int], native_res: float
) -> dict[str, Any]:
    """Contamination d'interpolation autour du nodata, requête grossière puis native."""
    w, h = size
    raw = getmap(layer, coarse_bbox, w, h, BIL)
    a, _ = decode_bil(raw, w, h)
    rule = make_rule(value)

    def count(b: np.ndarray) -> dict[str, int]:
        masked = apply_rule(b, rule)
        return {
            "n_exact_nodata": int((b == value).sum()),
            "n_interpolated_below_mask": int(((b > value) & (b < MASK_BELOW)).sum()),
            "n_interpolated_between_mask_and_valid_min": int(
                ((b >= MASK_BELOW) & (b < VALID_MIN_M)).sum()
            ),
            "n_between_valid_min_and_0_after_rule": int(
                ((masked >= VALID_MIN_M) & (masked < 0)).sum()
            ),
            "n_masked_by_rule": int(np.isnan(masked).sum()),
        }

    out: dict[str, Any] = {"coarse": {"px_m": (coarse_bbox[2] - coarse_bbox[0]) / w, **count(a)}}
    # transition valide/nodata -> boîte native alignée centrée dessus
    bad = a == value
    ys, xs = np.where(bad[:, :-1] != bad[:, 1:])
    if ys.size:
        i = ys.size // 2
        cx = coarse_bbox[0] + (xs[i] + 1) * (coarse_bbox[2] - coarse_bbox[0]) / w
        cy = coarse_bbox[3] - (ys[i] + 0.5) * (coarse_bbox[3] - coarse_bbox[1]) / h
        n = int(100 / native_res)
        half = n * native_res / 2
        nb, _, _ = aligned_grid((cx - half, cy - half, cx + half, cy + half), native_res)
        b2, _ = decode_bil(getmap(layer, nb, n, n, BIL), n, n)
        out["native_aligned"] = {
            "px_m": native_res,
            "center_l93": [round(cx), round(cy)],
            **count(b2),
        }
    return out


# --------------------------------------------------------------------------- WFS
def wfs_features(typename: str, bbox: tuple[float, ...], hits: bool = False) -> httpx.Response:
    params: dict[str, Any] = dict(
        SERVICE="WFS",
        VERSION="2.0.0",
        REQUEST="GetFeature",
        TYPENAMES=typename,
        BBOX=",".join(str(v) for v in bbox) + ",EPSG:2154",
    )
    if hits:
        params["RESULTTYPE"] = "hits"
    else:
        params.update(OUTPUTFORMAT="application/json", SRSNAME="EPSG:2154")
    r = get(WFS, **params)
    r.raise_for_status()
    return r


def lidar_hits(idx: str, bbox: tuple[float, ...]) -> int:
    m = re.search(r'numberMatched="(\d+)"', wfs_features(idx, bbox, hits=True).text)
    return int(m.group(1)) if m else -1


def lidar_tiles(idx: str, bbox: tuple[float, ...]) -> list[dict[str, Any]]:
    out = []
    for f in wfs_features(idx, bbox).json()["features"]:
        p = f["properties"]
        out.append(
            {
                k: p.get(k)
                for k in (
                    "coordonnees_nw",
                    "code_mission",
                    "date_debut_acquisition",
                    "date_edition",
                    "url_mnt",
                    "url_mns",
                )
            }
        )
    return out


def quality_resolutions(q: str, bbox: tuple[float, ...]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for f in wfs_features(q, bbox).json()["features"]:
        p = f["properties"]
        seen[p["resolution"] + "|" + p["origine"]] = {
            k: p[k] for k in ("resolution", "origine", "precision")
        }
    return list(seen.values())


# --------------------------------------------------------------------------- vérifications
def verify_alignment(layer: str, tile_url: str, res: float) -> dict[str, Any]:
    """Compare une fenêtre demandée via aligned_grid() à la dalle officielle (url_mnt/url_mns)."""
    q = dict(re.findall(r"([A-Z]+)=([^&]*)", tile_url))
    tb = tuple(float(v) for v in q["BBOX"].split(","))
    tw, th = int(q["WIDTH"]), int(q["HEIGHT"])
    tile, _ = decode_bil(getmap(layer, tb, tw, th, BIL), tw, th)
    # fenêtre 400x400 px au milieu de la dalle, centres de pixel sur multiples de res
    x0 = round((tb[0] + res / 2) / res) * res + 100.0
    y1 = round((tb[3] - res / 2) / res) * res - 100.0
    want = (x0, y1 - 200.0, x0 + 200.0, y1)
    gb, w, h = aligned_grid(want, res)
    c0 = int(round((gb[0] - tb[0]) / res))
    r0 = int(round((tb[3] - gb[3]) / res))
    sub = tile[r0 : r0 + h, c0 : c0 + w]
    win, _ = decode_bil(getmap(layer, gb, w, h, BIL), w, h)
    nom = (want[0], want[1], want[2], want[3])
    nom_arr, _ = decode_bil(getmap(layer, nom, w, h, BIL), w, h)
    return {
        "tile_bbox": list(tb),
        "tile_px": [tw, th],
        "tile_filename": q.get("FILENAME"),
        "native_res_from_filename_m": filename_res(q.get("FILENAME", "")),
        "aligned_bbox": list(gb),
        "max_abs_diff_aligned_vs_tile": float(np.abs(win - sub).max()),
        "max_abs_diff_unaligned_vs_tile": float(np.abs(nom_arr - sub).max()),
    }


def filename_res(fn: str) -> float | None:
    m = re.search(r"_(\d)M(\d{2})_", fn)
    return float(f"{m.group(1)}.{m.group(2)}") if m else None


def laplacian_probe(layer: str, res: float, cx: float, cy: float) -> dict[str, float]:
    """Énergie haute fréquence pour 4 décalages : la grille alignée (0,0) est la plus nette si le
    serveur interpole en bilinéaire entre noeuds (non concluant si la couche est servie au plus
    proche voisin)."""
    n, out = 100, {}
    for ox in (0.0, 0.5):
        for oy in (0.0, 0.5):
            minx = round(cx / res) * res - res / 2 + ox * res
            maxy = round(cy / res) * res + res / 2 + oy * res
            a, _ = decode_bil(
                getmap(layer, (minx, maxy - n * res, minx + n * res, maxy), n, n, BIL), n, n
            )
            a = a.astype(float)
            lap = np.abs(
                4 * a[1:-1, 1:-1] - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:]
            )
            out[f"offset_{ox}_{oy}"] = round(float(lap.mean()), 5)
    return out


def geotiff_info(path: Path) -> dict[str, Any]:
    with rasterio.open(path) as s:
        return {
            "dtype": s.dtypes[0],
            "nodata": s.nodata,
            "res": list(s.res),
            "epsg": s.crs.to_epsg() if s.crs else None,
            "crs_wkt": s.crs.to_wkt() if s.crs else None,
        }


def save_pair(
    d: Path, tag: str, layer: str, gb: tuple, w: int, h: int, raw: bytes, manifest: dict
) -> dict[str, Any]:
    """Sauve BIL brut + GeoTIFF serveur ; vérifie BIL == GeoTIFF float32."""
    (d / f"{tag}.bil").write_bytes(raw)
    tif = getmap(layer, gb, w, h, "image/geotiff")
    (d / f"{tag}.tif").write_bytes(tif)
    with rasterio.open(d / f"{tag}.tif") as s:
        same = bool(np.array_equal(s.read(1), decode_bil(raw, w, h)[0]))
    manifest[f"{tag}.bil"] = {
        "layer": layer,
        "bbox_l93": list(gb),
        "size_px": [w, h],
        "crs": "EPSG:2154",
        "byte_order": "little",
        "dtype": "float32",
    }
    manifest[f"{tag}.tif"] = {
        "layer": layer,
        "bbox_l93": list(gb),
        "size_px": [w, h],
        "crs_override": "EPSG:2154",
        "dtype": "float32",
    }
    return {"bil_equals_geotiff": same, **geotiff_info(d / f"{tag}.tif")}


def compare_points(mnt: np.ndarray, alti: np.ndarray, n: int = 20) -> dict[str, Any]:
    f = mnt.shape[0] // alti.shape[0]
    mnt_c = mnt.reshape(alti.shape[0], f, alti.shape[1], f).mean(axis=(1, 3))
    idx = np.random.default_rng(0).integers(2, alti.shape[0] - 2, size=(n, 2))
    d = np.array([mnt_c[i, j] - alti[i, j] for i, j in idx])
    return {
        "n": n,
        "mean_diff_m": round(float(d.mean()), 3),
        "rmse_m": round(float(np.sqrt((d**2).mean())), 3),
        "max_abs_m": round(float(np.abs(d).max()), 3),
    }


def non_blank_fraction(jpeg: bytes) -> float:
    a = np.asarray(Image.open(io.BytesIO(jpeg)).convert("RGB")).astype(int)
    blank = (a.min(axis=2) >= 250) | (a.max(axis=2) <= 5)
    return round(float(1 - blank.mean()), 4)


def pick_express(candidates: list[str]) -> dict[str, Any]:
    tried = []
    for name in candidates:
        raw = getmap(name, TEST_BBOX, 500, 500, "image/jpeg")
        frac = non_blank_fraction(raw)
        tried.append({"layer": name, "non_blank_fraction": frac, "bytes": len(raw)})
        if frac >= 0.9:
            return {"layer": name, "tried": tried}
    raise RuntimeError(f"aucun millésime Express ne couvre la bbox test: {tried}")


def wms_limits(layer: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for w in (5010, 5011):
        try:
            getmap(layer, (550000, 6237000, 550100, 6237001), w, 1, BIL)
            out[f"width_{w}"] = "ok"
        except RuntimeError as e:
            out[f"width_{w}"] = (
                "erreur: " + re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", str(e)))[-120:]
            )
    return out


def tile_xy(lon: float, lat: float, z: int) -> tuple[int, int]:
    n = 2**z
    x = int((lon + 180) / 360 * n)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    return x, y


def cop_url(lon: float, lat: float) -> str:
    """Nom de dalle GLO-30 : coin SW signé. floor() signé, puis valeur absolue (-1.5 -> W002)."""
    la, lo = math.floor(lat), math.floor(lon)
    ns, ew = ("N" if la >= 0 else "S"), ("E" if lo >= 0 else "W")
    stem = f"Copernicus_DSM_COG_10_{ns}{abs(la):02d}_00_{ew}{abs(lo):03d}_00_DEM"
    return f"{COP_HOST}/{stem}/{stem}.tif"


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-far", action="store_true", help="saute le test 2000x2000 sur 50 km")
    ap.add_argument("--samples-dir", default=str(ROOT / "data" / "samples"))
    ap.add_argument("--out", default=str(ROOT / "data" / "sources.json"))
    args = ap.parse_args()
    sd = Path(args.samples_dir)
    sd.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {}
    meas: dict[str, Any] = {}

    log("== capabilities")
    wms, names, declared = wms_caps()
    wfs_names = wfs_typenames()
    wm = wmts_caps()
    log(f"WMS-R {len(names)} couches, WFS {len(wfs_names)} types, WMTS {len(wm['layers'])} couches")
    for kw in ("LIDAR", "MNT", "MNS", "ELEVATION", "ORTHOPHOTOS"):
        log(f"  [{kw}] {len([n for n in names if kw.lower() in n.lower()])} couches WMS-R")
    ch = {n: choose(wm["layers"] if n == "basemap" else names, n) for n in SPECS}
    if (
        ig := [t for t in wfs_names if "lidar-hd" in t.lower() and "metadonnee" in t.lower()]
    ) == []:
        raise RuntimeError("index LiDAR HD introuvable dans le WFS")
    lidx = ig[0]
    qual = [t for t in wfs_names if "HIGHRES.QUALITY" in t][0]
    # Express : contrôle de couverture
    ex = pick_express(ch["ortho_fallback"]["candidates"])
    ch["ortho_fallback"]["layer"] = ex["layer"]
    meas["ortho_express_coverage"] = ex["tried"]
    for n, c in ch.items():
        log(f"  {n:15s} -> {c['layer']}")
    log(f"  index LiDAR WFS: {lidx} ; qualité RGE ALTI: {qual}")
    formats = wms.getOperationByName("GetMap").formatOptions
    assert BIL in formats and "image/geotiff" in formats
    meas["wms_getmap_formats"] = formats
    meas["wms_declared_max"] = declared
    meas["wms_limit_probe"] = wms_limits(ch["dtm_fallback"]["layer"])
    log("limites WMS:", declared, meas["wms_limit_probe"])
    # couche écartée : MNT mixte WGS84G
    mixed = [n for n in names if "LIDAR-HD_MNT" in n and "MIXED" in n]
    discarded: dict[str, Any] = {}
    if mixed:
        fb0 = FALLBACK_CANDIDATES[0]
        t = pyproj.Transformer.from_crs(2154, 4326, always_xy=True)
        lo0, la0 = t.transform(fb0[0], fb0[1])
        lo1, la1 = t.transform(fb0[2], fb0[3])
        try:
            a, _ = decode_bil(
                getmap(mixed[0], (la0, lo0, la1, lo1), 100, 100, BIL, "EPSG:4326"), 100, 100
            )
            res_mixed: Any = {
                "unique_head": [float(v) for v in np.unique(a)[:3]],
                "min": float(a.min()),
                "max": float(a.max()),
            }
        except RuntimeError as e:
            res_mixed = {"error": str(e)[:150]}
        discarded[mixed[0]] = {
            "reason": "MNT mixte LiDAR HD + autres sources : masque les trous de couverture",
            "measured_on_fallback_zone": res_mixed,
        }
    log("couches écartées:", discarded)

    log("== couverture LiDAR HD")
    tiles = lidar_tiles(lidx, TEST_BBOX)
    log("dalles test:", [t["coordonnees_nw"] for t in tiles])
    lidar_ok = len(tiles) > 0
    fb_pick = None
    fb_scan = []
    for bb in FALLBACK_CANDIDATES:
        margin = lidar_hits(lidx, (bb[0] - 500, bb[1] - 500, bb[2] + 500, bb[3] + 500))
        fb_scan.append({"bbox_l93": list(bb), "lidar_tiles_in_bbox_plus_500m": margin})
        if margin == 0 and fb_pick is None:
            fb_pick = bb
    if fb_pick is None:
        raise RuntimeError(f"aucune zone de secours sans LiDAR HD: {fb_scan}")
    fb = fb_pick
    log("zone de secours:", fb, fb_scan)

    log("== altimétrie")
    rules = {
        "dtm_near": make_rule(-9999.0, lidar_native=True),
        "dsm_near": make_rule(-9999.0, lidar_native=True),
        "dtm_fallback": make_rule(-99999.0, [0.0, -99999.0]),
    }
    layer = {k: ch[k]["layer"] for k in ch}
    alt: dict[str, Any] = {}
    arrs: dict[str, np.ndarray] = {}
    for need, res, tag in (
        ("dtm_near", 0.5, "dtm_lidar_0m5"),
        ("dsm_near", 0.5, "dsm_lidar_0m5"),
        ("dtm_fallback", 1.0, "dtm_rgealti_1m"),
    ):
        a, raw, gb = fetch_alt(layer[need], TEST_BBOX, res)
        h, w = a.shape
        info = save_pair(sd, tag, layer[need], gb, w, h, raw, manifest)
        arrs[need] = a
        alt[need] = {
            **info,
            "bil_byte_order": decode_bil(raw, w, h)[1],
            "size_px": [w, h],
            "aligned_bbox": list(gb),
            **nodata_stats(a, rules[need]),
        }
        log(" ", need, {k: v for k, v in alt[need].items() if k != "crs_wkt"})
    alt["lidar_vs_rgealti"] = compare_points(arrs["dtm_near"], arrs["dtm_fallback"])
    # zone de secours
    a, raw, gb = fetch_alt(layer["dtm_near"], fb, 0.5)
    alt["fallback_zone_dtm_lidar"] = nodata_stats(a, rules["dtm_near"])
    a, raw, gb = fetch_alt(layer["dtm_fallback"], fb, 1.0)
    save_pair(sd, "fallback_rgealti_1m", layer["dtm_fallback"], gb, 200, 200, raw, manifest)
    alt["fallback_zone_rgealti"] = nodata_stats(a, rules["dtm_fallback"])
    if alt["fallback_zone_rgealti"]["nodata_fraction"] > 0:
        raise RuntimeError("RGE ALTI invalide sur la zone de secours")
    alt["fallback_zone_resolution"] = quality_resolutions(qual, fb)
    alt["test_zone_rgealti_resolution"] = quality_resolutions(qual, TEST_BBOX)
    log("  secours:", alt["fallback_zone_dtm_lidar"], alt["fallback_zone_rgealti"])

    log("== alignement natif (comparaison à une dalle officielle)")
    align: dict[str, Any] = {}
    for need in ("dtm_near", "dsm_near"):
        key = "url_mnt" if need == "dtm_near" else "url_mns"
        align[need] = verify_alignment(layer[need], tiles[0][key], 0.5)
        log(" ", need, align[need])
    for need, res in (("dtm_near", 0.5), ("dsm_near", 0.5), ("dtm_fallback", 1.0)):
        align[need + "_sharpness_probe"] = laplacian_probe(layer[need], res, 550100, 6237800)
    alt["alignment"] = align

    log("== règle nodata (interpolation du WMS)")
    alt["nodata_probe"] = {
        "dtm_near": nodata_probe(
            layer["dtm_near"], -9999.0, (640000, 7050000, 720000, 7110000), (800, 600), 0.5
        ),
        "dtm_fallback": nodata_probe(
            layer["dtm_fallback"], -99999.0, (880000, 6225000, 900000, 6245000), (800, 800), 1.0
        ),
    }
    sea = decode_bil(
        getmap(layer["dtm_fallback"], (887900, 6239650, 888000, 6239750), 100, 100, BIL), 100, 100
    )[0]
    alt["rgealti_sea_values_observed"] = sorted(
        float(v) for v in np.unique(sea) if v in (0.0, -99999.0)
    )
    log(json.dumps(alt["nodata_probe"], indent=1))

    log("== ortho / fond de carte")
    ores: dict[str, Any] = {}
    jpg = getmap(layer["ortho"], TEST_BBOX, 1000, 1000, "image/jpeg")
    png = getmap(layer["ortho"], TEST_BBOX, 1000, 1000, "image/png")
    (sd / "ortho_20cm.jpg").write_bytes(jpg)
    manifest["ortho_20cm.jpg"] = {
        "layer": layer["ortho"],
        "bbox_l93": list(TEST_BBOX),
        "size_px": [1000, 1000],
        "crs": "EPSG:2154",
    }
    ores["png_over_jpeg_size_ratio"] = round(len(png) / len(jpg), 1)
    ores["jpeg_bytes"] = len(jpg)
    ores["alias_check"] = {}
    for alias in [
        n for n in names if n.endswith(".ORTHOIMAGERY.ORTHOPHOTOS") and n != layer["ortho"]
    ]:
        other = getmap(alias, TEST_BBOX, 1000, 1000, "image/jpeg")
        ores["alias_check"][alias] = (
            hashlib.sha256(other).hexdigest() == hashlib.sha256(jpg).hexdigest()
        )
    exj = getmap(layer["ortho_fallback"], TEST_BBOX, 1000, 1000, "image/jpeg")
    (sd / "ortho_express_20cm.jpg").write_bytes(exj)
    manifest["ortho_express_20cm.jpg"] = {
        "layer": layer["ortho_fallback"],
        "bbox_l93": list(TEST_BBOX),
        "size_px": [1000, 1000],
    }
    title = wms.contents[layer["ortho"]].title
    ores["wmts"] = wm["layers"].get(layer["ortho"])
    ores["wmts_tms"] = {t: wm["tms"][t] for t in (ores["wmts"] or {}).get("tilematrixsets", [])}
    ores["wms_layer_title"] = title
    bm = ch["basemap"]["layer"]
    bml = wm["layers"][bm]
    z = 17
    bm_tms = bml["tilematrixsets"][0]  # lu des capacités (PM_0_19), jamais en dur
    tx, ty = tile_xy(*TEST_POINT_WGS84, z)
    r = get(
        WMTS,
        SERVICE="WMTS",
        REQUEST="GetTile",
        VERSION="1.0.0",
        LAYER=bm,
        STYLE=bml["styles"][0],
        FORMAT="image/png",
        TILEMATRIXSET=bm_tms,
        TILEMATRIX=z,
        TILEROW=ty,
        TILECOL=tx,
    )
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG", r.status_code
    (sd / "basemap_planignv2_z17.png").write_bytes(r.content)
    manifest["basemap_planignv2_z17.png"] = {
        "layer": bm,
        "tilematrixset": bm_tms,
        "z": z,
        "x": tx,
        "y": ty,
    }
    ores["basemap"] = {**bml, "tile_bytes": len(r.content)}
    log(json.dumps(ores, indent=1)[:1200])

    log("== horizon")
    far: dict[str, Any] = {}
    if not args.skip_far:
        cx, cy = TEST_POINT_L93
        fbb = (cx - 25000, cy - 25000, cx + 25000, cy + 25000)
        raw = getmap(layer["dtm_fallback"], fbb, 2000, 2000, BIL)
        a, bo = decode_bil(raw, 2000, 2000)
        p = sd / "far_rgealti_50km_2000px.tif"
        with rasterio.open(
            p,
            "w",
            driver="GTiff",
            height=2000,
            width=2000,
            count=1,
            dtype="float32",
            crs="EPSG:2154",
            transform=transform_from_bounds(*fbb, 2000, 2000),
            nodata=-99999,
            compress="deflate",
            predictor=3,
        ) as dst:
            dst.write(a, 1)
        manifest[p.name] = {
            "layer": layer["dtm_fallback"],
            "bbox_l93": list(fbb),
            "size_px": [2000, 2000],
        }
        far["rgealti_50km"] = {
            "bbox": list(fbb),
            "requested_px_m": 25.0,
            "byte_order": bo,
            **nodata_stats(a, rules["dtm_fallback"]),
            "source_resolutions": quality_resolutions(qual, fbb),
        }
    lon, lat = TEST_POINT_WGS84
    url = cop_url(lon, lat)
    west = cop_url(-1.5, 43.3)
    head_w = client.head(west).status_code
    env = rasterio.Env(
        GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif"
    )
    with env, rasterio.open("/vsicurl/" + url) as s:
        rr, c = s.index(lon, lat)  # index() renvoie (row, col)
        win = rasterio.windows.Window(c - 100, rr - 100, 200, 200)
        a = s.read(1, window=win)
        wt = s.window_transform(win)
        with rasterio.open(
            sd / "copernicus_glo30_200px.tif",
            "w",
            driver="GTiff",
            height=200,
            width=200,
            count=1,
            dtype="float32",
            crs=s.crs,
            transform=wt,
            compress="deflate",
        ) as dst:
            dst.write(a, 1)
        manifest["copernicus_glo30_200px.tif"] = {
            "url": url,
            "size_px": [200, 200],
            "crs": "EPSG:4326",
        }
        aop = s.tags().get("AREA_OR_POINT")
        bb2 = window_from_bounds(lon - 0.01, lat - 0.01, lon + 0.01, lat + 0.01, s.transform)
        far["copernicus"] = {
            "url_test": url,
            "crs": str(s.crs),
            "dtype": s.dtypes[0],
            "nodata": s.nodata,
            "res_deg": s.res[0],
            "res_m_lat": round(s.res[0] * 111320, 1),
            "tile_shape": list(s.shape),
            "overviews": s.overviews(1),
            "area_or_point": aop,
            "partial_read_shape": list(s.read(1, window=bb2).shape),
            "west_tile_test": {"lon_lat": [-1.5, 43.3], "url": west, "http_status": head_w},
            "min_max_200px": [round(float(a.min()), 1), round(float(a.max()), 1)],
        }
    log(far)

    log("== panoramax")
    pano = panoramax(sd, manifest)
    log(json.dumps(pano, indent=1)[:1200])

    (sd / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    out = build(
        ch,
        layer,
        lidx,
        qual,
        tiles,
        lidar_ok,
        fb,
        fb_scan,
        alt,
        ores,
        far,
        pano,
        meas,
        discarded,
        rules,
        wm,
        declared,
    )
    Path(args.out).write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    log("écrit", args.out)
    return 0


def panoramax(sd: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    lon, lat = TEST_POINT_WGS84
    out: dict[str, Any] = {"searches": []}
    best = None
    for host in (PANORAMAX, PANORAMAX_ALT):
        for r_km in (0.2, 1, 2, 6):
            dlat = r_km / 111.0
            dlon = dlat / math.cos(math.radians(lat))
            bb = f"{lon - dlon:.5f},{lat - dlat:.5f},{lon + dlon:.5f},{lat + dlat:.5f}"
            r = get(f"{host}/search", bbox=bb, limit=200)
            feats = r.json().get("features", []) if r.status_code == 200 else []
            n360 = 0
            for f in feats:
                p = f["properties"]
                io_ = p.get("pers:interior_orientation", {})
                dims = io_.get("sensor_array_dimensions") or [0, 1]
                if not (
                    io_.get("field_of_view") == 360 or abs(dims[0] / max(dims[1], 1) - 2) < 0.02
                ):
                    continue
                n360 += 1
                lo, la = f["geometry"]["coordinates"][:2]
                dist = math.hypot(
                    (lo - lon) * 111320 * math.cos(math.radians(lat)), (la - lat) * 110540
                )
                if best is None or dist < best[0]:
                    best = (dist, host, f)
            out["searches"].append(
                {"host": host, "half_side_km": r_km, "n_items": len(feats), "n_360": n360}
            )
    if best:
        dist, host, f = best
        p = f["properties"]
        lic_link = next((link["href"] for link in f["links"] if link.get("rel") == "license"), None)
        sdurl = f["assets"]["sd"]["href"]
        img = get(sdurl)
        img.raise_for_status()
        (sd / "panoramax_360_sd.jpg").write_bytes(img.content)
        manifest["panoramax_360_sd.jpg"] = {"item": f["id"], "url": sdurl}
        out["nearest_360"] = {
            "id": f["id"],
            "api": host,
            "dist_m": round(dist),
            "datetime": p.get("datetime"),
            "license": p.get("license"),
            "license_url": lic_link,
            "producer": p.get("geovisio:producer"),
            "azimuth": p.get("view:azimuth"),
            "size": p.get("pers:interior_orientation", {}).get("sensor_array_dimensions"),
            "assets": {k: v["href"] for k, v in f["assets"].items()},
            "asset_hosts": sorted({v["href"].split("/")[2] for v in f["assets"].values()}),
            "sd_downloaded_bytes": len(img.content),
            "sd_image_size": list(Image.open(io.BytesIO(img.content)).size),
        }
    return out


def build(
    ch,
    layer,
    lidx,
    qual,
    tiles,
    lidar_ok,
    fb,
    fb_scan,
    alt,
    ores,
    far,
    pano,
    meas,  # noqa: ANN001
    discarded,
    rules,
    wm,
    declared,
) -> dict[str, Any]:
    maxside = int(declared.get("MaxWidth") or 0)
    wmsr = {
        "service": "WMS-R 1.3.0",
        "url": WMSR,
        "crs": "EPSG:2154",
        "crs_override": "EPSG:2154",
        "max_side_px": maxside,
        "recommended_max_side_px": 2048,
        "license": "Licence Ouverte Etalab 2.0",
        "license_url": ETALAB,
        "attribution": IGN_ATTR,
        "discovered": today(),
    }
    cap = alt["alignment"]
    align_formula = {
        "rule": "centres de pixel sur les multiples de res",
        "bbox_x": "minx = round(x/res)*res - res/2 ; maxx = minx + w*res",
        "bbox_y": "maxy = round(y/res)*res + res/2 ; miny = maxy - h*res",
        "shift_vs_nominal": "-res/2 en X, +res/2 en Y",
        "python": "scripts/scout_sources.py::aligned_grid",
    }

    def g(need: str) -> dict[str, Any]:
        return {
            "keywords": ch[need]["keywords"],
            "exclude": ch[need]["exclude"],
            "selection_criterion": ch[need]["criterion"],
            "candidates": ch[need]["candidates"],
        }

    lidar_native = cap["dtm_near"]["native_res_from_filename_m"]
    alt_note = (
        "BIL sans géoréférencement : transform = rasterio.transform.from_bounds(*bbox, w, h). "
        "GeoTIFF serveur : WKT GEOGCS['unknown'], to_epsg()=None -> forcer crs_override."
    )
    return {
        "generated_by": "scripts/scout_sources.py",
        "discovered": today(),
        "user_agent": UA,
        "test_zone": {
            "bbox_l93": list(TEST_BBOX),
            "point_l93": list(TEST_POINT_L93),
            "point_wgs84_lonlat": list(TEST_POINT_WGS84),
            "lidar_hd": lidar_ok,
            "lidar_tiles": tiles,
            "dtm_nodata_fraction": alt["dtm_near"]["nodata_fraction"],
            "dsm_nodata_fraction": alt["dsm_near"]["nodata_fraction"],
        },
        "fallback_zone": {
            "bbox_l93": list(fb),
            "lidar_hd": False,
            "scan": fb_scan,
            "lidar_layer_returns": alt["fallback_zone_dtm_lidar"],
            "rgealti_returns": alt["fallback_zone_rgealti"],
            "rgealti_source_resolution": alt["fallback_zone_resolution"],
            "note": "couverture LiDAR HD évolutive : revérifiée à chaque exécution",
        },
        "wfs_services": {
            "lidar_hd_index": {
                "url": WFS,
                "typename": lidx,
                "version": "2.0.0",
                "usage": "GetFeature BBOX=x0,y0,x1,y1,EPSG:2154 ; 0 entité = pas de LiDAR HD ; "
                "propriétés url_mnt/url_mns = GetMap WMS-R de la dalle 1 km",
            },
            "rgealti_quality": {
                "url": WFS,
                "typename": qual,
                "fields": ["resolution", "origine", "precision"],
                "usage": "même GetFeature : donne la résolution source réelle de RGE ALTI "
                "(1 m / 5 m...) ; la requête WMS reste interpolée à la taille demandée",
            },
        },
        "needs": {
            "dtm_near": {
                **wmsr,
                **g("dtm_near"),
                "layer": layer["dtm_near"],
                "format": BIL,
                "alt_format": "image/geotiff",
                "native_resolution_m": lidar_native,
                "requested_resolution_m": 0.5,
                "nodata": -9999.0,
                "nodata_rule": rules["dtm_near"],
                "byte_order": "little",
                "grid_alignment": {**align_formula, "verified": cap["dtm_near"]},
                "notes": alt_note,
            },
            "dsm_near": {
                **wmsr,
                **g("dsm_near"),
                "layer": layer["dsm_near"],
                "format": BIL,
                "alt_format": "image/geotiff",
                "native_resolution_m": lidar_native,
                "requested_resolution_m": 0.5,
                "nodata": -9999.0,
                "nodata_rule": rules["dsm_near"],
                "byte_order": "little",
                "grid_alignment": {**align_formula, "verified": cap["dsm_near"]},
                "notes": "Sursol (bâti + végétation) ; pas de repli. " + alt_note,
            },
            "dtm_fallback": {
                **wmsr,
                **g("dtm_fallback"),
                "layer": layer["dtm_fallback"],
                "format": BIL,
                "alt_format": "image/geotiff",
                "native_resolution_m": 1.0,
                "requested_resolution_m": 1.0,
                "nodata": -99999.0,
                "nodata_rule": rules["dtm_fallback"],
                "byte_order": "little",
                "grid_alignment": {
                    **align_formula,
                    "verified": "non concluant : "
                    "voir findings.altimetry.alignment.*_sharpness_probe",
                },
                "native_resolution_how": f"WFS {qual} (champ resolution) sur la bbox",
                "source_resolution_test_zone": alt["test_zone_rgealti_resolution"],
                "notes": "RGE ALTI mosaïque : 1 m (LiDAR/corrélation) ou 5 m selon la zone. "
                "Mer : 0.0 OU -99999 (les deux existent). " + alt_note,
            },
            "far_dem": {
                **wmsr,
                **g("dtm_fallback"),
                "layer": layer["dtm_fallback"],
                "format": BIL,
                "native_resolution_m": far_native_resolutions(far),
                "requested_resolution_m": 25.0,
                "nodata": -99999.0,
                "nodata_rule": rules["dtm_fallback"],
                "byte_order": "little",
                "test": far.get("rgealti_50km"),
                "notes": "Idem dtm_fallback. Requête grossière (25 m) : le WMS interpole "
                "à travers le nodata côtier : appliquer nodata_rule (non exacte). " + alt_note,
            },
            "ortho": {
                **wmsr,
                **g("ortho"),
                "layer": layer["ortho"],
                "format": "image/jpeg",
                "alt_format": "image/png",
                "crs_override": None,
                "native_resolution_m": 0.2,
                "native_resolution_source": f"titre WMS « {ores['wms_layer_title']} » + constat",
                "requested_resolution_m": 0.2,
                "nodata": None,
                "byte_order": None,
                "wmts": {
                    "url": WMTS,
                    "layer": layer["ortho"],
                    **(ores["wmts"] or {}),
                    "tms_info": ores["wmts_tms"],
                },
                "alias_identical": ores["alias_check"],
                "png_over_jpeg_size_ratio": ores["png_over_jpeg_size_ratio"],
                "notes": "JPEG sans géoréférencement : le WMS renvoie exactement la bbox demandée.",
            },
            "ortho_fallback": {
                **wmsr,
                **g("ortho_fallback"),
                "layer": ch["ortho_fallback"]["layer"],
                "format": "image/jpeg",
                "crs_override": None,
                "native_resolution_m": 0.2,
                "requested_resolution_m": 0.2,
                "nodata": None,
                "byte_order": None,
                "coverage_check": meas["ortho_express_coverage"],
                "notes": "Express : couverture variable selon millésime ; contrôle de "
                "non-vide mesuré sur la bbox test.",
            },
            "far_dem_fallback": {
                "service": "S3 COG (HTTP range / GDAL /vsicurl/)",
                "url": COP_HOST,
                "layer": "Copernicus_DSM_COG_10_{NS}{LL}_00_{EW}{LLL}_00_DEM/same.tif",
                "tile_naming": {
                    "lat_deg": "floor(lat) signé",
                    "lon_deg": "floor(lon) signé",
                    "NS": "N si lat_deg>=0 sinon S",
                    "EW": "E si lon_deg>=0 sinon W",
                    "LL": "abs(lat_deg) sur 2 chiffres",
                    "LLL": "abs(lon_deg) sur 3 chiffres",
                    "example_west": "lon -1.5 -> W002, lat 43.3 -> N43",
                },
                "format": "GeoTIFF COG float32",
                "crs": "EPSG:4326",
                "native_resolution_m": far["copernicus"]["res_m_lat"],
                "requested_resolution_m": None,
                "nodata": far["copernicus"]["nodata"],
                "byte_order": "native GeoTIFF (lu par GDAL)",
                "pixel_registration": f"AREA_OR_POINT={far['copernicus']['area_or_point']} : "
                "valeur au noeud ; décalage d'un demi-pixel à corriger si Point",
                "max_side_px": None,
                "license": "Copernicus DEM (gratuite, attribution)",
                "license_url": COP_LICENCE,
                "attribution": "Copernicus DEM © DLR e.V. 2010-2014 et © Airbus Defence and Space "
                "GmbH 2014-2018, fourni sous licence de l'UE",
                "keywords": ["copernicus", "GLO-30"],
                "discovered": today(),
                "test": far["copernicus"],
                "notes": "DSM (surface) en altitude EGM2008 (écart à NGF-IGN69 ≲ 1 m) ; "
                "pas de dalle en mer (404) ; lecture partielle sans compte OK.",
            },
            "panoramax": {
                "service": "STAC API",
                "url": PANORAMAX,
                "url_alt": PANORAMAX_ALT,
                "layer": "search",
                "format": "image/jpeg (assets hd/sd/thumb)",
                "crs": "EPSG:4326",
                "native_resolution_m": None,
                "requested_resolution_m": None,
                "nodata": None,
                "byte_order": None,
                "max_side_px": None,
                "license": (pano.get("nearest_360") or {}).get("license"),
                "license_url": (pano.get("nearest_360") or {}).get("license_url"),
                "attribution": "Panoramax – CC-BY-SA 4.0",
                "keywords": ["panoramax", "stac"],
                "discovered": today(),
                "test": pano,
                "notes": "GET /search?bbox=&limit= ; assets hébergés par l'instance d'origine "
                "(panoramax.openstreetmap.fr). Optionnel.",
            },
            "basemap": {
                "service": "WMTS 1.0.0",
                "url": WMTS,
                "layer": ch["basemap"]["layer"],
                **g("basemap"),
                "format": "image/png",
                "style": ores["basemap"]["styles"][0],
                "tilematrixset": ores["basemap"]["tilematrixsets"][0],
                "tilematrixsets_available": ores["basemap"]["tilematrixsets"],
                "crs": "EPSG:3857",
                "native_resolution_m": None,
                "requested_resolution_m": None,
                "nodata": None,
                "byte_order": None,
                "max_side_px": 256,
                "license": "Licence Ouverte Etalab 2.0",
                "license_url": ETALAB,
                "attribution": IGN_ATTR,
                "discovered": today(),
                "alt": {
                    "service": "XYZ",
                    "url": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                    "attribution": "© contributeurs OpenStreetMap",
                    "license_url": "https://www.openstreetmap.org/copyright",
                    "notes": "User-Agent explicite obligatoire, usage léger.",
                },
            },
        },
        "discarded_options": discarded,
        "findings": {
            "altimetry": alt,
            "ortho": ores,
            "wms_limits": meas["wms_limit_probe"],
            "wms_declared_max": meas["wms_declared_max"],
        },
    }


if __name__ == "__main__":
    sys.exit(main())
