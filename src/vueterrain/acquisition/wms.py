"""Accès WMS-R / WFS de la Géoplateforme : GetMap tuilé (BIL/GeoTIFF float32, JPEG), index WFS.

Les tuiles brutes sont mises en cache (clé = service + couche + bbox de tuile + pas + format).
Aucun nom de couche n'est codé en dur : l'appelant passe un `Need` issu de sources.json.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from vueterrain.acquisition.cache import DiskCache
from vueterrain.acquisition.grid import Grid, Tile, place
from vueterrain.acquisition.http import AcquisitionError, HttpClient
from vueterrain.acquisition.sources import Need, WfsService

WFS_TTL_S = 7 * 24 * 3600.0  # la couverture LiDAR HD évolue : on revérifie chaque semaine
BIL_FORMAT_PREFIX = "image/x-bil"
GEOTIFF_FORMAT = "image/geotiff"

ProgressFn = Callable[[float], None]


def decode_bil(raw: bytes, w: int, h: int, byte_order: str = "<") -> NDArray[np.float32]:
    """BIL 32 bits sans en-tête (little-endian pour la Géoplateforme) -> (h, w) float32."""
    if len(raw) != w * h * 4:
        raise AcquisitionError(f"BIL de {len(raw)} octets, attendu {w * h * 4} ({w}x{h} float32)")
    a = np.frombuffer(raw, dtype=f"{byte_order}f4").reshape(h, w).astype(np.float32)
    finite = np.isfinite(a)
    if not finite.all() or np.abs(a[finite]).max(initial=0) > 1e7:
        raise AcquisitionError("BIL incohérent (non finis ou valeurs aberrantes) : endianness ?")
    return a


def decode_geotiff(raw: bytes, w: int, h: int) -> NDArray[np.float32]:
    """GeoTIFF float32 serveur. Son CRS (WKT « unknown », EPSG None) est ignoré : le CRS est
    imposé par `crs_override` de sources.json ; l'emprise vient de la requête (grille alignée)."""
    from rasterio.io import MemoryFile

    with MemoryFile(raw) as mf, mf.open() as ds:
        if ds.count < 1 or ds.dtypes[0] != "float32":
            raise AcquisitionError(f"GeoTIFF inattendu : dtype={ds.dtypes}")
        if (ds.height, ds.width) != (h, w):
            raise AcquisitionError(f"GeoTIFF {ds.width}x{ds.height}, attendu {w}x{h}")
        a: NDArray[np.float32] = ds.read(1).astype(np.float32)
    return a


def check_image(raw: bytes, w: int | None = None, h: int | None = None) -> None:
    """Vérifie qu'une image est décodable (et de la bonne taille) avant mise en cache."""
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception as e:
        raise AcquisitionError(f"image illisible : {e}") from e
    if w is not None and h is not None and img.size != (w, h):
        raise AcquisitionError(f"image {img.size}, attendu {(w, h)}")


@dataclass(frozen=True, slots=True)
class LidarCoverage:
    """Couverture LiDAR HD d'une emprise : nombre de dalles, fraction, noms."""

    n_tiles: int
    fraction: float  # part de la bbox couverte par l'emprise des dalles de l'index
    tiles: tuple[str, ...]


class WmsFetcher:
    """GetMap WMS-R et features WFS, avec cache disque et contrôle des hôtes."""

    def __init__(self, client: HttpClient, cache: DiskCache) -> None:
        """`client` HTTP et `cache` utilisés par toutes les requêtes."""
        self.client = client
        self.cache = cache

    # ------------------------------------------------------------------ GetMap
    def getmap(
        self,
        need: Need,
        layer: str,
        bbox: tuple[float, float, float, float],
        w: int,
        h: int,
        fmt: str,
        res: float,
    ) -> bytes:
        """GetMap WMS 1.3.0 : octets bruts de l'image `fmt` pour `bbox` (en cache)."""
        crs = need.crs or "EPSG:2154"
        key = DiskCache.make_key(need.service + "|" + need.url, layer, bbox, res, fmt, f"{w}x{h}")

        def fetch() -> bytes:
            params = {
                "SERVICE": "WMS",
                "VERSION": "1.3.0",
                "REQUEST": "GetMap",
                "LAYERS": layer,
                "STYLES": "",
                "CRS": crs,
                "BBOX": ",".join(f"{v:.6f}" for v in bbox),
                "WIDTH": w,
                "HEIGHT": h,
                "FORMAT": fmt,
                "EXCEPTIONS": "text/xml",
            }
            return self.client.get(need.url, params=params).content

        def validate(raw: bytes) -> None:
            if fmt.startswith(BIL_FORMAT_PREFIX):
                decode_bil(raw, w, h, need.byte_order_code)
            elif fmt == GEOTIFF_FORMAT:
                decode_geotiff(raw, w, h)
            else:
                check_image(raw, w, h)

        return self.cache.get_or_fetch(key, fetch, validate=validate)

    def fetch_elevation(
        self,
        need: Need,
        grid: Grid,
        layer: str | None = None,
        use_geotiff: bool = False,
        progress: ProgressFn | None = None,
    ) -> NDArray[np.float32]:
        """Altitudes brutes (nodata NON masqué) sur toute la grille, assemblées tuile par tuile.

        La grille étant alignée, l'assemblage est un placement direct par indices : aucune
        couture ni rééchantillonnage.
        """
        layer = layer or need.layer
        if not layer:
            raise AcquisitionError(f"{need.name}: pas de couche dans sources.json")
        fmt = (need.raw.get("alt_format") or GEOTIFF_FORMAT) if use_geotiff else need.format
        if not fmt:
            raise AcquisitionError(f"{need.name}: pas de format dans sources.json")
        out = np.full(grid.shape, np.nan, dtype=np.float32)
        tiles = list(grid.tiles(need.tile_px))
        for i, t in enumerate(tiles):
            raw = self.getmap(need, layer, t.bbox, t.cols, t.rows, fmt, grid.res)
            place(out, t, self._decode(raw, need, fmt, t))
            if progress:
                progress((i + 1) / len(tiles))
        return out

    @staticmethod
    def _decode(raw: bytes, need: Need, fmt: str, t: Tile) -> NDArray[np.float32]:
        if fmt.startswith(BIL_FORMAT_PREFIX):
            return decode_bil(raw, t.cols, t.rows, need.byte_order_code)
        return decode_geotiff(raw, t.cols, t.rows)

    def fetch_rgb(
        self, need: Need, layer: str, grid: Grid, progress: ProgressFn | None = None
    ) -> NDArray[np.uint8]:
        """Ortho RGB uint8 de la grille, tuilée selon `need.tile_px`."""
        fmt = need.format or "image/jpeg"
        out = np.zeros((*grid.shape, 3), dtype=np.uint8)
        tiles = list(grid.tiles(need.tile_px))
        for i, t in enumerate(tiles):
            raw = self.getmap(need, layer, t.bbox, t.cols, t.rows, fmt, grid.res)
            img = Image.open(io.BytesIO(raw)).convert("RGB")
            if img.size != (t.cols, t.rows):
                raise AcquisitionError(f"image {img.size}, attendu {(t.cols, t.rows)}")
            place(out, t, np.asarray(img, dtype=np.uint8))
            if progress:
                progress((i + 1) / len(tiles))
        return out

    # ------------------------------------------------------------------ WFS
    def wfs_features(
        self, svc: WfsService, bbox: tuple[float, float, float, float]
    ) -> list[dict[str, Any]]:
        """Features GeoJSON d'un WFS (GetFeature) dans `bbox`, en cache 7 jours."""
        key = DiskCache.make_key("WFS|" + svc.url, svc.typename, bbox, 0.0, "json")

        def fetch() -> bytes:
            params = {
                "SERVICE": "WFS",
                "VERSION": svc.version,
                "REQUEST": "GetFeature",
                "TYPENAMES": svc.typename,
                "BBOX": ",".join(f"{v:.3f}" for v in bbox) + ",EPSG:2154",
                "OUTPUTFORMAT": "application/json",
                "SRSNAME": "EPSG:2154",
            }
            return self.client.get(svc.url, params=params).content

        def validate(raw: bytes) -> None:
            try:
                if not isinstance(json.loads(raw)["features"], list):
                    raise ValueError("features")
            except (ValueError, KeyError, TypeError) as e:
                raise AcquisitionError(f"réponse WFS illisible ({svc.typename})") from e

        raw = self.cache.get_or_fetch(key, fetch, max_age_s=WFS_TTL_S, validate=validate)
        return list(json.loads(raw)["features"])

    def lidar_coverage(
        self, svc: WfsService, bbox: tuple[float, float, float, float]
    ) -> LidarCoverage:
        """Couverture LiDAR HD d'après l'index WFS : 0 entité = pas de LiDAR HD."""
        from shapely.geometry import box, shape
        from shapely.ops import unary_union

        feats = self.wfs_features(svc, bbox)
        names = tuple(str(f.get("properties", {}).get("coordonnees_nw", "?")) for f in feats)
        if not feats:
            return LidarCoverage(0, 0.0, ())
        zone = box(*bbox)
        union = unary_union([shape(f["geometry"]) for f in feats if f.get("geometry")])
        frac = float(union.intersection(zone).area / zone.area) if not union.is_empty else 0.0
        return LidarCoverage(len(feats), min(frac, 1.0), names)

    def source_resolution(
        self, svc: WfsService, bbox: tuple[float, float, float, float]
    ) -> float | None:
        """Résolution source RGE ALTI la plus grossière présente dans `bbox` (WFS qualité)."""
        feats = self.wfs_features(svc, bbox)
        vals: list[float] = []
        for f in feats:
            m = re.search(r"([\d.,]+)\s*m", str(f.get("properties", {}).get("resolution", "")))
            if m:
                vals.append(float(m.group(1).replace(",", ".")))
        return max(vals) if vals else None
