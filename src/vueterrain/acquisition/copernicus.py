"""Repli lointain : Copernicus DEM GLO-30 (COG sur AWS open data), lecture fenêtrée.

* Nom de dalle : `floor(lat)` / `floor(lon)` signés puis valeur absolue (N/S, E/W), règle lue dans
  `needs.far_dem_fallback.tile_naming` de sources.json (lon -1,5 -> W002, lat 43,3 -> N43).
* Lecture : seule la fenêtre utile de chaque dalle est lue (GDAL `/vsicurl/`, requêtes HTTP range).
  GDAL applique déjà la correction d'un demi-pixel du `AREA_OR_POINT=Point` (vérifié : bornes de
  la dalle N43 E001 = 0,99986…, 1,99986…).
* Reprojection EPSG:4326 -> EPSG:2154 par `rasterio.warp.reproject` (bilinéaire).
* C'est un MNS (DSM, surface) en altitudes EGM2008 (écart à NGF-IGN69 ≲ 1 m) : consigné dans
  `Provenance`.
"""

from __future__ import annotations

import contextlib
import io
import math
from collections.abc import Callable, Iterator
from typing import Any

import numpy as np
from numpy.typing import NDArray

from vueterrain.acquisition.cache import DiskCache
from vueterrain.acquisition.grid import Grid
from vueterrain.acquisition.http import AcquisitionError, HttpClient
from vueterrain.acquisition.sources import Need
from vueterrain.domain import Provenance

DatasetOpener = Callable[[str], contextlib.AbstractContextManager[Any]]

COPERNICUS_NOTE = (
    "Copernicus GLO-30 est un MNS (DSM, surface : végétation et bâti inclus) en altitudes "
    "EGM2008 (écart à NGF-IGN69 ≲ 1 m), résolution ≈ 30 m ; utilisé en repli lointain."
)


def tile_name(lon_deg: int, lat_deg: int) -> str:
    """Identifiant de dalle d'après les règles de `tile_naming` (floor signé)."""
    ns = "N" if lat_deg >= 0 else "S"
    ew = "E" if lon_deg >= 0 else "W"
    return f"Copernicus_DSM_COG_10_{ns}{abs(lat_deg):02d}_00_{ew}{abs(lon_deg):03d}_00_DEM"


def tile_url(need: Need, lon_deg: int, lat_deg: int) -> str:
    """URL de la dalle ; le motif vient de `layer` (`...{NS}{LL}_00_{EW}{LLL}_00_DEM/same.tif`)."""
    name = tile_name(lon_deg, lat_deg)
    pattern = need.layer or ""
    # le motif d'exemple finit par « /same.tif » : le fichier porte le nom de la dalle
    suffix = pattern.rsplit("/", 1)[-1].replace("same", name) if "/" in pattern else f"{name}.tif"
    return f"{need.url.rstrip('/')}/{name}/{suffix}"


def tiles_for_lonlat_bounds(
    lon_min: float, lat_min: float, lon_max: float, lat_max: float
) -> list[tuple[int, int]]:
    """Dalles (lon_deg, lat_deg) recouvrant l'emprise, par floor signé."""
    return [
        (lo, la)
        for la in range(math.floor(lat_min), math.floor(lat_max) + 1)
        for lo in range(math.floor(lon_min), math.floor(lon_max) + 1)
    ]


@contextlib.contextmanager
def _open_vsicurl(url: str) -> Iterator[Any]:
    import rasterio

    with (
        rasterio.Env(
            GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
            CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif",
            GDAL_HTTP_USERAGENT="vueterrain (+open data)",
            GDAL_HTTP_TIMEOUT="30",
            GDAL_HTTP_MAX_RETRY="3",
            GDAL_HTTP_RETRY_DELAY="1",
        ),
        rasterio.open("/vsicurl/" + url) as ds,
    ):
        yield ds


HEAD_TTL_S = 30 * 24 * 3600.0


class CopernicusProvider:
    """Altitudes Copernicus GLO-30 (MNS, EGM2008) lues par GDAL sur S3 (`/vsicurl/`)."""

    def __init__(
        self,
        need: Need,
        client: HttpClient,
        opener: DatasetOpener | None = None,
        cache: DiskCache | None = None,
    ) -> None:
        """`opener` injectable (tests) ; `cache` pour le tableau reprojeté et les HEAD."""
        self.need = need
        self.client = client
        self.opener = opener or _open_vsicurl
        self.cache = cache

    def _tile_exists(self, url: str) -> bool:
        """HEAD (404 = pas de dalle, mer), résultat mis en cache, 404 compris."""
        if self.cache is None:
            return self.client.head(url).status_code != 404
        key = DiskCache.make_key("HEAD", url, (0, 0, 0, 0), 0.0, "status")

        def fetch() -> bytes:
            return str(self.client.head(url).status_code).encode()

        def validate(raw: bytes) -> None:
            if not raw.isdigit():
                raise AcquisitionError("statut HEAD invalide")

        raw = self.cache.get_or_fetch(key, fetch, max_age_s=HEAD_TTL_S, validate=validate)
        return int(raw) != 404

    def read(self, grid: Grid) -> tuple[NDArray[np.float32], Provenance, int]:
        """MNS Copernicus reprojeté sur `grid` (L93). Retourne (données, provenance, nb dalles).

        Les pixels sans dalle (mer) restent NaN. Le tableau reprojeté est mis en cache (clé :
        grille cible + dalles + résolution) : un 2e appel ne fait ni HEAD ni accès GDAL.
        """
        from pyproj import Transformer

        xmin, ymin, xmax, ymax = grid.bounds
        n = 41
        xs = np.concatenate(
            [
                np.linspace(xmin, xmax, n),
                np.full(n, xmax),
                np.linspace(xmax, xmin, n),
                np.full(n, xmin),
            ]
        )
        ys = np.concatenate(
            [
                np.full(n, ymin),
                np.linspace(ymin, ymax, n),
                np.full(n, ymax),
                np.linspace(ymax, ymin, n),
            ]
        )
        lon, lat = Transformer.from_crs("EPSG:2154", "EPSG:4326", always_xy=True).transform(xs, ys)
        pad = 3 * 0.000278  # quelques pixels de marge pour l'interpolation
        lon_min, lon_max = float(np.min(lon)) - pad, float(np.max(lon)) + pad
        lat_min, lat_max = float(np.min(lat)) - pad, float(np.max(lat)) + pad
        tiles = tiles_for_lonlat_bounds(lon_min, lat_min, lon_max, lat_max)

        key = DiskCache.make_key(
            "COPERNICUS", self.need.layer or "", grid.bounds, grid.res, "npz",
            ",".join(tile_name(lo, la) for lo, la in tiles) + f"|{grid.shape}",
        )  # fmt: skip

        def validate(raw: bytes) -> None:
            try:
                with np.load(io.BytesIO(raw), allow_pickle=False) as z:
                    ok = z["data"].shape == grid.shape and z["data"].dtype == np.float32
                    int(z["used"])
            except Exception as e:
                raise AcquisitionError(f"cache Copernicus illisible : {e}") from e
            if not ok:
                raise AcquisitionError("cache Copernicus de forme inattendue")

        raw: bytes | None = None
        failures: list[str] = []
        if self.cache is not None:
            raw = self.cache.get(key)
            if raw is not None:
                try:
                    validate(raw)
                except AcquisitionError:
                    raw = None
        if raw is None:
            data, used, failures = self._compute(grid, tiles, (lon_min, lat_min, lon_max, lat_max))
            buf = io.BytesIO()
            np.savez(buf, data=data, used=np.int64(used))
            raw = buf.getvalue()
            if self.cache is not None and not failures:  # jamais de résultat partiel en cache
                self.cache.put(key, raw)
        with np.load(io.BytesIO(raw), allow_pickle=False) as z:
            dst = z["data"].astype(np.float32)
            used = int(z["used"])
        prov = Provenance(
            source="Copernicus DEM GLO-30 (AWS open data, COG)",
            layer=self.need.layer or "",
            url=self.need.url,
            resolution=self.need.native_res,
            license=self.need.license,
            attribution=self.need.attribution,
            fallback_used=True,
            nodata_fraction=float(np.isnan(dst).mean()),
            notes=(
                COPERNICUS_NOTE,
                f"{used} dalle(s) lue(s) en fenêtré via HTTP range",
                *((f"dalle(s) en échec ignorée(s) : {'; '.join(failures)}",) if failures else ()),
            ),
        )
        return dst, prov, used

    def _compute(
        self,
        grid: Grid,
        tiles: list[tuple[int, int]],
        lonlat: tuple[float, float, float, float],
    ) -> tuple[NDArray[np.float32], int, list[str]]:
        from rasterio.errors import RasterioError
        from rasterio.transform import Affine
        from rasterio.warp import Resampling, reproject
        from rasterio.windows import Window, from_bounds

        lon_min, lat_min, lon_max, lat_max = lonlat
        dst = np.full(grid.shape, np.nan, dtype=np.float32)
        dst_transform = Affine(*grid.transform.to_affine_tuple())
        used = 0
        failures: list[str] = []
        for lo, la in tiles:
            url = tile_url(self.need, lo, la)
            if not self._tile_exists(url):  # pas de dalle (mer)
                continue
            self.client.note_external(url)  # GDAL accède au réseau hors du client httpx
            try:
                with self.opener(url) as ds:
                    win = from_bounds(lon_min, lat_min, lon_max, lat_max, transform=ds.transform)
                    win = win.round_offsets(op="floor").round_lengths(op="ceil")
                    win = win.intersection(Window(0, 0, ds.width, ds.height))
                    if win.width <= 0 or win.height <= 0:
                        continue
                    src = ds.read(1, window=win).astype(np.float32)
                    src_transform = ds.window_transform(win)
                    src_nodata = ds.nodata
                    src_crs = ds.crs
            except (RasterioError, OSError) as e:
                failures.append(f"{tile_name(lo, la)} ({e})")  # les autres dalles restent utiles
                continue
            reproject(
                source=src,
                destination=dst,
                src_transform=src_transform,
                src_crs=src_crs,
                src_nodata=src_nodata,
                dst_transform=dst_transform,
                dst_crs=grid.bbox.crs,
                dst_nodata=np.nan,
                resampling=Resampling.bilinear,
                init_dest_nodata=False,
            )
            used += 1
        if used == 0:
            why = f" ; échecs : {'; '.join(failures)}" if failures else ""
            raise AcquisitionError(
                "lecture Copernicus impossible : aucune dalle lue sur l'emprise "
                f"(mer ou hors zone){why}"
            )
        return dst, used, failures
