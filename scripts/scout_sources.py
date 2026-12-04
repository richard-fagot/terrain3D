#!/usr/bin/env python
# ruff: noqa: E501, SIM117
"""Reconnaissance des sources de données réelles (Géoplateforme IGN, Copernicus, Panoramax).

Rejouable : ``uv run python scripts/scout_sources.py [--skip-far] [--out data/sources.json]``.

Étapes :
  1. lit les GetCapabilities WMS-R / WMTS et cherche les couches par mots-clés (aucun nom supposé :
     chaque nom retenu est vérifié présent dans les capabilities, sinon la découverte échoue) ;
  2. vérifie la couverture LiDAR HD via l'index WFS ``IGNF_LIDAR-HD_METADONNEE:metadata`` ;
  3. télécharge 1 échantillon par couche dans ``data/samples/`` et mesure float32 / endianness /
     nodata / plausibilité ; compare MNT LiDAR HD et RGE ALTI ;
  4. teste l'horizon (RGE ALTI grande emprise, Copernicus GLO-30 en lecture partielle) ;
  5. interroge Panoramax (STAC) ; 6. écrit ``data/sources.json``.

Seuls hôtes contactés : data.geopf.fr, copernicus-dem-30m.s3.amazonaws.com, api.panoramax.xyz,
panoramax.ign.fr, tile.openstreetmap.org.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pyproj
import rasterio
from owslib.wms import WebMapService
from rasterio.windows import from_bounds

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "data" / "samples"
UA = "VueTerrain-scout/0.1 (+recherche geodata; contact: aucun)"
GPF = "https://data.geopf.fr"
WMSR = f"{GPF}/wms-r/wms"
WMTS = f"{GPF}/wmts"
WFS = f"{GPF}/wfs/ows"
LIDAR_INDEX = "IGNF_LIDAR-HD_METADONNEE:metadata"
PANORAMAX = "https://api.panoramax.xyz/api"
PANORAMAX_FALLBACK = "https://panoramax.ign.fr/api"
COP_HOST = "https://copernicus-dem-30m.s3.amazonaws.com"
BIL = "image/x-bil;bits=32"

TEST_BBOX = (550000.0, 6237700.0, 550200.0, 6237900.0)
TEST_POINT_L93 = (550114.3, 6237783.3)
TEST_POINT_WGS84 = (1.156199, 43.223504)  # lon, lat
# Zone de secours : choisie par balayage de villes (voir find_fallback) ; revérifiée à chaque run.
FALLBACK_BBOX = (704200.0, 7059200.0, 704400.0, 7059400.0)

# Mots-clés par besoin : la première couche dont le nom contient TOUS les mots-clés est retenue,
# dans l'ordre des préférences (pas de nom en dur : seulement des motifs).
KEYWORDS: dict[str, list[list[str]]] = {
    "dtm_near": [["LIDAR-HD", "MNT", "LAMB93"]],
    "dsm_near": [["LIDAR-HD", "MNS", "LAMB93"]],
    "dtm_fallback": [["ELEVATION.ELEVATIONGRIDCOVERAGE.HIGHRES"]],
    "far_dem": [["ELEVATION.ELEVATIONGRIDCOVERAGE.HIGHRES"]],
    "ortho": [["ORTHOIMAGERY.ORTHOPHOTOS"]],
    "ortho_fallback": [["ORTHOIMAGERY.ORTHOPHOTOS.ORTHO-EXPRESS"]],
    "basemap": [["PLANIGNV2"]],
}

client = httpx.Client(headers={"User-Agent": UA}, timeout=120, follow_redirects=True)


def log(*a: Any) -> None:
    print(*a, flush=True)


def get(url: str, **params: Any) -> httpx.Response:
    last: Exception | None = None
    for i in range(3):
        try:
            r = client.get(url, params=params or None)
            if r.status_code < 500:
                return r
        except httpx.HTTPError as e:  # retry avec backoff
            last = e
        import time

        time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"échec {url}: {last}")


# --------------------------------------------------------------------------- capabilities
def wms_layers() -> tuple[WebMapService, dict[str, Any]]:
    r = get(WMSR, SERVICE="WMS", REQUEST="GetCapabilities", VERSION="1.3.0")
    r.raise_for_status()
    wms = WebMapService(WMSR, version="1.3.0", xml=r.content)
    return wms, dict(wms.contents)


def wmts_ids() -> list[str]:
    r = get(WMTS, SERVICE="WMTS", REQUEST="GetCapabilities")
    r.raise_for_status()
    return sorted(set(re.findall(r"<ows:Identifier>([^<]*)</ows:Identifier>", r.text)))


def search(names: list[str], *kw: str) -> list[str]:
    return [n for n in names if all(k.lower() in n.lower() for k in kw)]


def pick(names: list[str], need: str) -> tuple[str, list[str]]:
    for kws in KEYWORDS[need]:
        hits = search(names, *kws)
        if hits:
            # préférence : nom le plus court (couche « générique »), puis millésime le plus récent
            def key(n: str) -> tuple[int, int]:
                m = re.search(r"(\d{4})$", n)
                return (len(re.sub(r"\.\d{4}$", "", n)), -int(m.group(1)) if m else 0)

            return sorted(hits, key=key)[0], kws
    raise RuntimeError(f"aucune couche pour {need}: {KEYWORDS[need]}")


# --------------------------------------------------------------------------- GetMap helpers
def getmap(layer: str, bbox: tuple[float, ...], w: int, h: int, fmt: str) -> bytes:
    r = get(
        WMSR,
        SERVICE="WMS",
        VERSION="1.3.0",
        REQUEST="GetMap",
        LAYERS=layer,
        STYLES="",
        CRS="EPSG:2154",
        BBOX=",".join(f"{v:.4f}" for v in bbox),
        WIDTH=w,
        HEIGHT=h,
        FORMAT=fmt,
    )
    if r.status_code != 200 or "xml" in r.headers.get("content-type", ""):
        raise RuntimeError(f"GetMap {layer}: {r.status_code} {r.text[:200]}")
    return r.content


def decode_bil(raw: bytes, w: int, h: int) -> tuple[np.ndarray, str]:
    """Décode un BIL 32 bits en choisissant l'endianness plausible (altitudes < 10 km)."""
    best, best_bo = None, ""
    for bo in ("<f4", ">f4"):
        a = np.frombuffer(raw, dtype=bo).reshape(h, w).astype(np.float32)
        ok = np.isfinite(a) & (np.abs(a) < 20000) | (a <= -9000) & (a >= -100000)
        if best is None or ok.mean() > best[1]:
            best, best_bo = (a, ok.mean()), bo
    assert best is not None
    return best[0], ("little" if best_bo == "<f4" else "big")


def stats(a: np.ndarray, nodata: float) -> dict[str, Any]:
    m = np.isnan(a) | (a == nodata) | (a < -1000)
    v = a[~m]
    return {
        "nodata_fraction": round(float(m.mean()), 5),
        "min": round(float(v.min()), 2) if v.size else None,
        "max": round(float(v.max()), 2) if v.size else None,
        "mean": round(float(v.mean()), 2) if v.size else None,
    }


# --------------------------------------------------------------------------- LiDAR HD index
def lidar_tiles(bbox: tuple[float, ...]) -> list[dict[str, Any]]:
    """Dalles 1 km LiDAR HD intersectant la bbox (index WFS Géoplateforme)."""
    r = get(
        WFS,
        SERVICE="WFS",
        VERSION="2.0.0",
        REQUEST="GetFeature",
        TYPENAMES=LIDAR_INDEX,
        OUTPUTFORMAT="application/json",
        SRSNAME="EPSG:2154",
        BBOX=",".join(str(v) for v in bbox) + ",EPSG:2154",
    )
    r.raise_for_status()
    out = []
    for f in r.json()["features"]:
        p = f["properties"]
        out.append(
            {
                "name": p["coordonnees_nw"],
                "mission": p["code_mission"],
                "acquisition": p["date_debut_acquisition"],
                "edition": p["date_edition"],
                "url_mnt": p["url_mnt"],
                "url_mns": p["url_mns"],
            }
        )
    return out


def lidar_hits(bbox: tuple[float, ...]) -> int:
    r = get(
        WFS,
        SERVICE="WFS",
        VERSION="2.0.0",
        REQUEST="GetFeature",
        TYPENAMES=LIDAR_INDEX,
        RESULTTYPE="hits",
        BBOX=",".join(str(v) for v in bbox) + ",EPSG:2154",
    )
    return int(re.search(r'numberMatched="(\d+)"', r.text).group(1))  # type: ignore[union-attr]


def find_fallback() -> dict[str, Any]:
    """Cherche (balayage de grandes villes) une zone 200 m SANS LiDAR HD ; documente le résultat."""
    t = pyproj.Transformer.from_crs(4326, 2154, always_xy=True)
    cands = {"Lille": (3.06, 50.63), "Dunkerque": (2.38, 51.03), "Amiens": (2.30, 49.89),
             "Calais": (1.86, 50.95), "Valenciennes": (3.52, 50.36)}  # fmt: skip
    res = {}
    for n, (lo, la) in cands.items():
        x, y = t.transform(lo, la)
        x, y = round(x / 200) * 200, round(y / 200) * 200
        res[n] = lidar_hits((x - 300, y - 300, x + 500, y + 500))
    return res


# --------------------------------------------------------------------------- main steps
def sample_alt(layer: str, bbox: tuple[float, ...], px: float, tag: str) -> dict[str, Any]:
    w = h = int(round((bbox[2] - bbox[0]) / px))
    raw = getmap(layer, bbox, w, h, BIL)
    a, bo = decode_bil(raw, w, h)
    (SAMPLES / f"{tag}.bil").write_bytes(raw)
    tif = getmap(layer, bbox, w, h, "image/geotiff")
    (SAMPLES / f"{tag}.tif").write_bytes(tif)
    with rasterio.open(SAMPLES / f"{tag}.tif") as s:
        t = s.read(1)
        info = {
            "geotiff_dtype": s.dtypes[0],
            "geotiff_nodata": s.nodata,
            "geotiff_crs": str(s.crs)[:40],
            "geotiff_res": list(s.res),
        }
        same = bool(np.array_equal(t, a))
    return {"bil_byte_order": bo, "bil_equals_geotiff": same, "size_px": [w, h], **info}


def compare_points(mnt: np.ndarray, alti: np.ndarray, n: int = 20) -> dict[str, Any]:
    """Compare MNT LiDAR (rééchantillonné au pas RGE ALTI) et RGE ALTI sur n points."""
    f = mnt.shape[0] // alti.shape[0]
    mnt_c = mnt.reshape(alti.shape[0], f, alti.shape[1], f).mean(axis=(1, 3))
    rng = np.random.default_rng(0)
    idx = rng.integers(2, alti.shape[0] - 2, size=(n, 2))
    d = np.array([mnt_c[i, j] - alti[i, j] for i, j in idx])
    return {
        "n": n,
        "mean_diff_m": round(float(d.mean()), 3),
        "rmse_m": round(float(np.sqrt((d**2).mean())), 3),
        "max_abs_m": round(float(np.abs(d).max()), 3),
    }


def far_dem_test(layer: str) -> dict[str, Any]:
    cx, cy = TEST_POINT_L93
    half = 25000
    bbox = (cx - half, cy - half, cx + half, cy + half)
    raw = getmap(layer, bbox, 2000, 2000, BIL)
    a, bo = decode_bil(raw, 2000, 2000)
    from rasterio.transform import from_bounds as tfb

    with rasterio.open(
        SAMPLES / "far_rgealti_50km_2000px.tif", "w", driver="GTiff", height=2000, width=2000,
        count=1, dtype="float32", crs="EPSG:2154", transform=tfb(*bbox, 2000, 2000),
        nodata=-99999, compress="deflate", predictor=3,
    ) as dst:  # fmt: skip
        dst.write(a, 1)
    return {"bbox": bbox, "px_m": 25.0, "byte_order": bo, **stats(a, -99999)}


def copernicus_tile(lon: float, lat: float) -> str:
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    la, lo = int(math.floor(abs(lat))), int(math.floor(abs(lon)))
    stem = f"Copernicus_DSM_COG_10_{ns}{la:02d}_00_{ew}{lo:03d}_00_DEM"
    return f"{COP_HOST}/{stem}/{stem}.tif"


def copernicus_test() -> dict[str, Any]:
    lon, lat = TEST_POINT_WGS84
    url = copernicus_tile(lon, lat)
    d = 0.01
    with rasterio.Env(
        GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif"
    ):
        with rasterio.open("/vsicurl/" + url) as s:
            win = from_bounds(lon - d, lat - d, lon + d, lat + d, s.transform)
            a = s.read(1, window=win)
            return {
                "url_pattern": f"{COP_HOST}/Copernicus_DSM_COG_10_{{N|S}}{{lat:02d}}_00_{{E|W}}{{lon:03d}}_00_DEM/"
                "Copernicus_DSM_COG_10_{N|S}{lat:02d}_00_{E|W}{lon:03d}_00_DEM.tif",
                "url_test": url,
                "crs": str(s.crs),
                "dtype": s.dtypes[0],
                "nodata": s.nodata,
                "res_deg": s.res[0],
                "tile_shape": list(s.shape),
                "overviews": s.overviews(1),
                "partial_read_shape": list(a.shape),
                "partial_read_min_max": [round(float(a.min()), 1), round(float(a.max()), 1)],
            }


def panoramax_test() -> dict[str, Any]:
    lon, lat = TEST_POINT_WGS84
    out: dict[str, Any] = {"searches": []}
    nearest = None
    for host in (PANORAMAX, PANORAMAX_FALLBACK):
        for r_km in (0.2, 1, 2, 6):
            dlat = r_km / 111.0
            dlon = dlat / math.cos(math.radians(lat))
            bb = f"{lon - dlon:.5f},{lat - dlat:.5f},{lon + dlon:.5f},{lat + dlat:.5f}"
            r = get(f"{host}/search", bbox=bb, limit=200)
            feats = r.json().get("features", []) if r.status_code == 200 else []
            out["searches"].append({"host": host, "half_side_km": r_km, "n": len(feats)})
            for f in feats:
                lo, la = f["geometry"]["coordinates"][:2]
                dist = math.hypot(
                    (lo - lon) * 111320 * math.cos(math.radians(lat)), (la - lat) * 110540
                )
                p = f["properties"]
                io = p.get("pers:interior_orientation", {})
                dims = io.get("sensor_array_dimensions") or [0, 1]
                is360 = io.get("field_of_view") == 360 or abs(dims[0] / max(dims[1], 1) - 2) < 0.02
                if is360 and (nearest is None or dist < nearest["dist_m"]):
                    nearest = {"id": f["id"], "dist_m": round(dist), "is_360": True, "azimuth": p.get("view:azimuth"), "size": dims,
                               "datetime": p.get("datetime"), "license": p.get("license"),
                               "asset_hosts": sorted({a["href"].split("/")[2] for a in f["assets"].values()}),
                               "assets": {k: v["href"] for k, v in f["assets"].items()}}  # fmt: skip
    out["nearest_360"] = nearest
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-far", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "data" / "sources.json"))
    args = ap.parse_args()
    SAMPLES.mkdir(parents=True, exist_ok=True)
    today = dt.date.today().isoformat()

    log("== capabilities")
    wms, contents = wms_layers()
    names = list(contents)
    ids_wmts = wmts_ids()
    log(f"WMS-R: {len(names)} couches ; WMTS: {len(ids_wmts)}")
    for kw in ("LIDAR", "MNT", "MNS", "ELEVATION", "ORTHOPHOTOS"):
        hit = search(names, kw)
        log(f"  [{kw}] {len(hit)} couches WMS-R, ex.: {hit[:3]}")
    chosen = {}
    for need in KEYWORDS:
        pool = ids_wmts if need == "basemap" else names
        chosen[need], _ = pick(pool, need)
        log(f"  {need:15s} -> {chosen[need]}")
    fmts = wms.getOperationByName("GetMap").formatOptions
    log("formats GetMap:", fmts)
    assert BIL in fmts

    log("== couverture LiDAR HD")
    tiles = lidar_tiles(TEST_BBOX)
    log(f"dalles test: {[t['name'] for t in tiles]}")
    fb = find_fallback()
    log("balayage zones sans LiDAR HD (nb dalles):", fb)
    fb_hits = lidar_hits((FALLBACK_BBOX[0] - 500, FALLBACK_BBOX[1] - 500,
                          FALLBACK_BBOX[2] + 500, FALLBACK_BBOX[3] + 500))  # fmt: skip
    log("zone de secours, dalles LiDAR dans bbox+500 m:", fb_hits)

    log("== altimétrie (échantillons)")
    res: dict[str, Any] = {}
    tag = "dtm_lidar_0m5"
    res["dtm_near"] = sample_alt(chosen["dtm_near"], TEST_BBOX, 0.5, tag)
    mnt, _ = decode_bil((SAMPLES / f"{tag}.bil").read_bytes(), 400, 400)
    res["dtm_near"].update(stats(mnt, -9999))
    res["dsm_near"] = sample_alt(chosen["dsm_near"], TEST_BBOX, 0.5, "dsm_lidar_0m5")
    mns, _ = decode_bil((SAMPLES / "dsm_lidar_0m5.bil").read_bytes(), 400, 400)
    res["dsm_near"].update(stats(mns, -9999))
    res["dtm_fallback"] = sample_alt(chosen["dtm_fallback"], TEST_BBOX, 1.0, "dtm_rgealti_1m")
    alti, _ = decode_bil((SAMPLES / "dtm_rgealti_1m.bil").read_bytes(), 200, 200)
    res["dtm_fallback"].update(stats(alti, -99999))
    res["lidar_vs_rgealti"] = compare_points(mnt, alti)
    res["mnh_max_m"] = round(float(np.nanmax(mns - mnt)), 2)
    res["fallback_zone_dtm_lidar"] = stats(
        decode_bil(getmap(chosen["dtm_near"], FALLBACK_BBOX, 200, 200, BIL), 200, 200)[0], -9999
    )
    res["fallback_zone_rgealti"] = sample_alt(
        chosen["dtm_fallback"], FALLBACK_BBOX, 1.0, "fallback_rgealti_1m"
    )
    fa, _ = decode_bil((SAMPLES / "fallback_rgealti_1m.bil").read_bytes(), 200, 200)
    res["fallback_zone_rgealti"].update(stats(fa, -99999))
    # nodata RGE ALTI en BIL : sonde en mer (Méditerranée au large de Marseille)
    sea = decode_bil(
        getmap(chosen["dtm_fallback"], (868000, 6200000, 869000, 6201000), 100, 100, BIL), 100, 100
    )[0]
    res["rgealti_sea_probe"] = {"unique": [float(v) for v in np.unique(sea)[:3]]}
    for k, v in res.items():
        log(f"  {k}: {v}")

    log("== ortho")
    ores: dict[str, Any] = {}
    for need, tag2 in (("ortho", "ortho_20cm"), ("ortho_fallback", "ortho_express_20cm")):
        raw = getmap(chosen[need], TEST_BBOX, 1000, 1000, "image/jpeg")
        (SAMPLES / f"{tag2}.jpg").write_bytes(raw)
        ores[need] = {
            "layer": chosen[need],
            "jpeg_bytes": len(raw),
            "magic_ok": raw[:2] == b"\xff\xd8",
        }
    ores["wmts_formats"] = (
        "ORTHOIMAGERY.ORTHOPHOTOS WMTS: image/jpeg, TileMatrixSet PM_0_19 (max ~0.3 m/px)"
    )
    log(ores)

    log("== horizon")
    far: dict[str, Any] = {}
    if not args.skip_far:
        far["rgealti_50km"] = far_dem_test(chosen["far_dem"])
    far["copernicus"] = copernicus_test()
    log(far)

    log("== panoramax")
    pano = panoramax_test()
    log(json.dumps(pano, indent=1)[:1500])

    out = build_sources(today, chosen, tiles, fb, res, ores, far, pano)
    Path(args.out).write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    log("écrit", args.out)
    return 0


def build_sources(today, chosen, tiles, fb, res, ores, far, pano) -> dict[str, Any]:  # noqa: ANN001
    ign_lic = "Licence Ouverte Etalab 2.0"
    ign_attr = "© IGN – Licence Ouverte Etalab 2.0"
    wmsr = {"service": "WMS-R 1.3.0", "url": WMSR, "crs": "EPSG:2154", "license": ign_lic,
            "attribution": ign_attr, "discovered": today}  # fmt: skip
    kw = {k: v[0] for k, v in KEYWORDS.items()}
    return {
        "generated_by": "scripts/scout_sources.py",
        "discovered": today,
        "user_agent": UA,
        "test_zone": {
            "bbox_l93": list(TEST_BBOX),
            "point_l93": list(TEST_POINT_L93),
            "point_wgs84_lonlat": list(TEST_POINT_WGS84),
            "lidar_hd": True,
            "lidar_tiles": tiles,
            "dtm_nodata_fraction": res["dtm_near"]["nodata_fraction"],
            "dsm_nodata_fraction": res["dsm_near"]["nodata_fraction"],
        },  # fmt: skip
        "fallback_zone": {
            "bbox_l93": list(FALLBACK_BBOX),
            "lidar_hd": False,
            "place": "Lille (Nord), hors couverture LiDAR HD à la date de découverte",
            "lidar_layer_returns": res["fallback_zone_dtm_lidar"],
            "rgealti_returns": res["fallback_zone_rgealti"],
            "scan_tiles_count_by_city": fb,
        },  # fmt: skip
        "lidar_hd_index": {
            "service": "WFS 2.0.0",
            "url": WFS,
            "typename": LIDAR_INDEX,
            "note": "1 entité = dalle 1 km ; BBOX=...,EPSG:2154 ; 0 entité = pas de LiDAR HD ; "
            "champs url_mnt/url_mns = GetMap WMS-R GeoTIFF 2000x2000 (pas 0,5 m) de la dalle",
        },  # fmt: skip
        "needs": {
            "dtm_near": {
                **wmsr,
                "layer": chosen["dtm_near"],
                "format": BIL,
                "alt_format": "image/geotiff",
                "native_resolution_m": 0.5,
                "nodata": -9999.0,
                "byte_order": "little",
                "max_pixels_per_request": 5010 * 5010,
                "recommended_max_side_px": 2048,
                "keywords": kw["dtm_near"],
                "notes": "Sol nu LiDAR HD. Pas natif 0,5 m (noeuds sur coordonnees entieres : les dalles IGN utilisent BBOX decalee de +0,25 m, ex. 548999.75..549999.75). Hors couverture : tout a -9999. WMS limite a 5010 px/cote (5011 = erreur).",
            },  # fmt: skip
            "dsm_near": {
                **wmsr,
                "layer": chosen["dsm_near"],
                "format": BIL,
                "alt_format": "image/geotiff",
                "native_resolution_m": 0.5,
                "nodata": -9999.0,
                "byte_order": "little",
                "max_pixels_per_request": 5010 * 5010,
                "recommended_max_side_px": 2048,
                "keywords": kw["dsm_near"],
                "notes": "Sursol (bâti + végétation). Pas de repli : avertir.",
            },  # fmt: skip
            "dtm_fallback": {
                **wmsr,
                "layer": chosen["dtm_fallback"],
                "format": BIL,
                "alt_format": "image/geotiff",
                "native_resolution_m": 1.0,
                "nodata": -99999.0,
                "byte_order": "little",
                "max_pixels_per_request": 5010 * 5010,
                "recommended_max_side_px": 2048,
                "keywords": kw["dtm_fallback"],
                "notes": "RGE ALTI mosaïque (1 m où disponible, sinon 5 m) ; nodata GeoTIFF=-99999.",
            },  # fmt: skip
            "ortho": {
                **wmsr,
                "layer": chosen["ortho"],
                "format": "image/jpeg",
                "alt_format": "image/png",
                "native_resolution_m": 0.2,
                "nodata": None,
                "byte_order": None,
                "max_pixels_per_request": 5010 * 5010,
                "recommended_max_side_px": 2048,
                "keywords": kw["ortho"],
                "wmts": {
                    "url": WMTS,
                    "layer": chosen["ortho"],
                    "tilematrixset": "PM_0_19",
                    "format": "image/jpeg",
                },
                "notes": "Photographies aériennes RVB 20 cm (mosaïque BD ORTHO/Ortho HR). "
                "HR.ORTHOIMAGERY.ORTHOPHOTOS renvoie la même image (alias). PNG sans perte ~15x plus lourd.",
            },  # fmt: skip
            "ortho_fallback": {
                **wmsr,
                "layer": chosen["ortho_fallback"],
                "format": "image/jpeg",
                "native_resolution_m": 0.2,
                "nodata": None,
                "byte_order": None,
                "max_pixels_per_request": 5010 * 5010,
                "recommended_max_side_px": 2048,
                "keywords": kw["ortho_fallback"],
                "notes": "Ortho-Express RVB (millésime dans le nom de couche ; "
                "couche IGNF_ORTHOPHOTOS-MIXTE… limitée à 04/05, ignorée).",
            },  # fmt: skip
            "far_dem": {
                **wmsr,
                "layer": chosen["far_dem"],
                "format": BIL,
                "native_resolution_m": 25.0,
                "nodata": -99999.0,
                "byte_order": "little",
                "max_pixels_per_request": 5010 * 5010,
                "recommended_max_side_px": 2048,
                "keywords": kw["far_dem"],
                "test": far.get("rgealti_50km"),
                "notes": "Même couche que dtm_fallback ; 2000x2000 sur 50 km (25 m/px) OK. "
                "Altitudes NGF-IGN69 ; mer = valeur 0 ou nodata selon zone.",
            },  # fmt: skip
            "far_dem_fallback": {
                "service": "S3 COG (HTTP range / GDAL /vsicurl/)",
                "url": COP_HOST,
                "layer": far["copernicus"]["url_pattern"],
                "format": "GeoTIFF COG float32",
                "crs": "EPSG:4326",
                "native_resolution_m": 30.0,
                "nodata": far["copernicus"]["nodata"],
                "byte_order": "native (GeoTIFF)",
                "max_pixels_per_request": None,
                "keywords": ["copernicus", "GLO-30"],
                "license": "Copernicus DEM licence (gratuite, attribution)",
                "attribution": "Copernicus DEM © DLR e.V. 2010-2014 et © Airbus Defence "
                "and Space GmbH 2014-2018, fourni sous licence de l'UE",
                "discovered": today,
                "test": far["copernicus"],
                "notes": "DSM (surface, pas sol nu), altitudes EGM2008 (≈ NGF + 0-1 m en "
                "France ; à documenter), dalles 1°x1° nommées par coin SW. Lecture partielle sans compte OK.",
            },  # fmt: skip
            "panoramax": {
                "service": "STAC API",
                "url": PANORAMAX,
                "url_alt": PANORAMAX_FALLBACK,
                "layer": "search (collection globale)",
                "format": "image/jpeg (assets hd/sd/thumb)",
                "crs": "EPSG:4326",
                "native_resolution_m": None,
                "nodata": None,
                "byte_order": None,
                "max_pixels_per_request": None,
                "license": "CC-BY-SA 4.0",
                "attribution": "Panoramax – CC-BY-SA 4.0",
                "keywords": ["panoramax", "stac"],
                "discovered": today,
                "test": pano,
                "notes": "GET /search?bbox=...&limit=. Facultatif. Les assets pointent vers "
                "l'instance hébergeante (ex. panoramax.openstreetmap.fr) : hôte HORS liste autorisée.",
            },  # fmt: skip
            "basemap": {
                "service": "WMTS 1.0.0",
                "url": WMTS,
                "layer": chosen["basemap"],
                "format": "image/png",
                "style": "normal",
                "tilematrixset": "PM",
                "crs": "EPSG:3857",
                "native_resolution_m": None,
                "nodata": None,
                "byte_order": None,
                "max_pixels_per_request": 256 * 256,
                "license": ign_lic,
                "attribution": ign_attr,
                "keywords": kw["basemap"],
                "discovered": today,
                "alt": {
                    "service": "XYZ",
                    "url": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                    "attribution": "© contributeurs OpenStreetMap",
                    "notes": "User-Agent explicite obligatoire, usage léger.",
                },
                "notes": "Plan IGN v2 ; repli OSM.",
            },  # fmt: skip
        },
        "findings": {
            "altimetry_checks": {
                k: res[k]
                for k in (
                    "dtm_near",
                    "dsm_near",
                    "dtm_fallback",
                    "lidar_vs_rgealti",
                    "rgealti_sea_probe",
                )
            },
            "ortho": ores,
        },  # fmt: skip
    }


if __name__ == "__main__":
    sys.exit(main())
