"""Serveurs simulés (httpx.MockTransport) pour les tests d'acquisition hors réseau.

Le faux serveur évalue une fonction analytique de terrain aux centres de pixels de la requête
GetMap : on peut donc comparer exactement un raster assemblé à la vérité terrain.
"""

from __future__ import annotations

import io
import json
from collections.abc import Callable

import httpx
import numpy as np
from numpy.typing import NDArray
from PIL import Image

from vueterrain.acquisition import DiskCache, HttpClient
from vueterrain.acquisition.sources import Sources, load_sources

Mask = Callable[[NDArray[np.float64], NDArray[np.float64]], NDArray[np.bool_]]


def base_z(x: NDArray[np.float64], y: NDArray[np.float64]) -> NDArray[np.float64]:
    """Terrain linéaire : le rééchantillonnage bilinéaire le reproduit exactement."""
    return 300.0 + 0.01 * (x - 550000.0) + 0.02 * (y - 6237700.0)


def make_sources(tile_px: int | None = None) -> Sources:
    """Sources réelles ; `tile_px` réduit la taille de tuile pour forcer le multi-tuiles."""
    raw = json.loads(json.dumps(load_sources().raw))
    if tile_px:
        for n in raw["needs"].values():
            if n.get("recommended_max_side_px"):
                n["recommended_max_side_px"] = tile_px
    return Sources.from_dict(raw)


def _geotiff(z: NDArray[np.float32], xmin: float, ymax: float, xmax: float) -> bytes:
    """GeoTIFF float32 façon serveur IGN : CRS « unknown » (EPSG non reconnu)."""
    from rasterio.crs import CRS
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin

    h, w = z.shape
    px = (xmax - xmin) / w
    wkt = (
        'PROJCS["EPSG:2154",GEOGCS["unknown",DATUM["unnamed",SPHEROID["WGS 84",6378137,298.257]],'
        'PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]],'
        'PROJECTION["Lambert_Conformal_Conic_2SP"],PARAMETER["latitude_of_origin",46.5],'
        'PARAMETER["central_meridian",3],PARAMETER["standard_parallel_1",49],'
        'PARAMETER["standard_parallel_2",44],PARAMETER["false_easting",700000],'
        'PARAMETER["false_northing",6600000],UNIT["metre",1]]'
    )
    with MemoryFile() as mf:
        with mf.open(
            driver="GTiff", height=h, width=w, count=1, dtype="float32",
            crs=CRS.from_wkt(wkt), transform=from_origin(xmin, ymax, px, px),
        ) as ds:  # fmt: skip
            ds.write(z, 1)
        return mf.read()


class FakeGeoplateforme:
    def __init__(self, sources: Sources | None = None) -> None:
        self.sources = sources or load_sources()
        self.requests: list[httpx.Request] = []
        self.lidar_present = True
        self.lidar_hole: Mask | None = None  # pixels nodata (-9999) du LiDAR
        self.quarry: Mask | None = None  # fond de carrière réel à -12 m (MNT LiDAR)
        self.rge_hole: Mask | None = None  # pixels nodata (-99999) de RGE ALTI
        self.rge_mixed: (
            Callable[[NDArray[np.float32], NDArray[np.float64], NDArray[np.float64]], None] | None
        ) = None
        self.rge_resolution_label = "1 m"
        self.quality_status = 200
        self.blank_layers: set[str] = set()
        self.xml_layers: set[str] = set()
        self.copernicus_404 = False
        self.dsm_spike: Mask | None = None  # arbre isolé (+30 m) dans le MNS
        self.truncate = False  # réponse BIL tronquée (cache poisoning)

    # ------------------------------------------------------------------ helpers
    def _layers(self) -> dict[str, str]:
        n = self.sources.need
        return {
            "dtm": n("dtm_near").layer or "",
            "dsm": n("dsm_near").layer or "",
            "rge": n("dtm_fallback").layer or "",
        }

    def count(self, path_part: str) -> int:
        return sum(path_part in str(r.url) for r in self.requests)

    # ------------------------------------------------------------------ handler
    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = request.url.host
        q = dict(request.url.params)
        if host == "data.geopf.fr":
            if "wms-r" in request.url.path:
                return self._getmap(q)
            if "wfs" in request.url.path:
                return self._wfs(q)
        if host.startswith("copernicus-dem-30m") and request.method == "HEAD":
            return httpx.Response(404 if self.copernicus_404 else 200)
        return httpx.Response(404, text="inconnu")

    def _getmap(self, q: dict[str, str]) -> httpx.Response:
        layer = q["LAYERS"]
        if layer in self.xml_layers:
            return httpx.Response(
                200,
                headers={"content-type": "text/xml"},
                text='<ServiceExceptionReport><ServiceException code="LayerNotDefined">'
                "couche inconnue</ServiceException></ServiceExceptionReport>",
            )
        xmin, ymin, xmax, ymax = (float(v) for v in q["BBOX"].split(","))
        w, h = int(q["WIDTH"]), int(q["HEIGHT"])
        xs = xmin + (np.arange(w) + 0.5) * (xmax - xmin) / w
        ys = ymax - (np.arange(h) + 0.5) * (ymax - ymin) / h
        X, Y = np.meshgrid(xs, ys)
        layers = self._layers()
        if q["FORMAT"].startswith("image/jpeg"):
            if layer in self.blank_layers:
                img = np.full((h, w, 3), 255, np.uint8)
            else:
                g = ((X - xmin) / (xmax - xmin) * 200 + 20).astype(np.uint8)
                img = np.stack([g, g // 2 + 40, np.full_like(g, 90)], axis=-1)
            buf = io.BytesIO()
            Image.fromarray(img).save(buf, "JPEG", quality=95)
            return httpx.Response(
                200, headers={"content-type": "image/jpeg"}, content=buf.getvalue()
            )
        z = base_z(X, Y).astype(np.float32)
        if layer == layers["dtm"] or layer == layers["dsm"]:
            if layer == layers["dsm"]:
                z = z + 5.0
                if self.dsm_spike is not None:
                    z[self.dsm_spike(X, Y)] += 30.0
            elif self.quarry is not None:
                z[self.quarry(X, Y)] = -12.0
            if self.lidar_hole is not None:
                z[self.lidar_hole(X, Y)] = -9999.0
        elif layer == layers["rge"]:
            z = z + 0.3
            if self.rge_hole is not None:
                z[self.rge_hole(X, Y)] = -99999.0
            if self.rge_mixed is not None:
                self.rge_mixed(z, X, Y)
        else:
            return httpx.Response(400, text="couche ?")
        if q["FORMAT"] == "image/geotiff":
            return httpx.Response(
                200,
                headers={"content-type": "image/geotiff"},
                content=_geotiff(z, xmin, ymax, xmax),
            )
        body = z.astype("<f4").tobytes()
        if self.truncate:
            body = body[: len(body) // 2]
        return httpx.Response(200, headers={"content-type": "image/x-bil;bits=32"}, content=body)

    def _wfs(self, q: dict[str, str]) -> httpx.Response:
        tn = q["TYPENAMES"]
        if tn == self.sources.wfs_service("lidar_hd_index").typename:
            feats = []
            if self.lidar_present:
                poly = [
                    [[400000, 6100000], [700000, 6100000], [700000, 6400000], [400000, 6400000]]
                ]
                poly[0].append(poly[0][0])
                feats.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "MultiPolygon", "coordinates": [poly]},
                        "properties": {"coordonnees_nw": "0549-6238", "url_mnt": "x"},
                    }
                )
            body = {"type": "FeatureCollection", "features": feats}
        elif tn == self.sources.wfs_service("rgealti_quality").typename:
            if self.quality_status != 200:
                return httpx.Response(self.quality_status, text="erreur")
            body = {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": None,
                        "properties": {
                            "resolution": self.rge_resolution_label,
                            "origine": "test",
                            "precision": "n/a",
                        },
                    }
                ],
            }
        else:
            return httpx.Response(400, text="typename ?")
        return httpx.Response(
            200, headers={"content-type": "application/json;charset=UTF-8"}, json=body
        )


def make_env(
    tmp_path: object,
    server: FakeGeoplateforme | None = None,
    **client_kwargs: object,
) -> tuple[FakeGeoplateforme, HttpClient, DiskCache]:
    server = server or FakeGeoplateforme()
    client = HttpClient(
        transport=httpx.MockTransport(server),
        sleep=lambda s: None,
        max_rps=0,
        **client_kwargs,  # type: ignore[arg-type]
    )
    cache = DiskCache(str(tmp_path))
    return server, client, cache
