"""Tests hors réseau : relief lointain (RGE ALTI + Copernicus), Panoramax."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from pyproj import Transformer

from tests.test_acquisition_fakes import FakeGeoplateforme, base_z, make_env
from vueterrain.acquisition import (
    ALLOWED_HOSTS,
    AcquisitionError,
    DiskCache,
    GeoplateformeElevationProvider,
    HttpClient,
    find_nearest_360,
)
from vueterrain.acquisition.copernicus import CopernicusProvider, tile_url
from vueterrain.acquisition.grid import make_grid
from vueterrain.domain import Bbox, SurfaceKind

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_COP = ROOT / "data/samples/copernicus_glo30_200px.tif"
FAR = Bbox(549600, 6237300, 550600, 6238300)
BBOX_NEAR = Bbox(550000, 6237700, 550200, 6237900)  # dans la fenêtre de l'échantillon Copernicus


@contextlib.contextmanager
def sample_opener(url: str):  # type: ignore[no-untyped-def]
    import rasterio

    sample_opener.urls.append(url)  # type: ignore[attr-defined]
    with rasterio.open(SAMPLE_COP) as ds:
        yield ds


sample_opener.urls = []  # type: ignore[attr-defined]


def far_provider(tmp_path, server):  # type: ignore[no-untyped-def]
    sample_opener.urls.clear()  # type: ignore[attr-defined]
    server, client, cache = make_env(tmp_path, server)
    return (
        server,
        client,
        GeoplateformeElevationProvider(
            server.sources, client, cache, copernicus_opener=sample_opener
        ),
    )


def test_copernicus_url_from_sources():
    from vueterrain.acquisition import load_sources

    need = load_sources().need("far_dem_fallback")
    assert tile_url(need, 1, 43) == (
        "https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N43_00_E001_00_DEM/"
        "Copernicus_DSM_COG_10_N43_00_E001_00_DEM.tif"
    )
    assert "W002" in tile_url(need, -2, 43)


def test_far_dem_rgealti_only_when_no_holes(tmp_path):
    server, client, p = far_provider(tmp_path, FakeGeoplateforme())
    r = p.get_elevation(FAR, 25.0, SurfaceKind.FAR_DEM)
    assert r.res == 25.0 and r.data.dtype == np.float32
    assert len(r.provenance) == 1 and not r.provenance[0].fallback_used
    assert sample_opener.urls == []  # type: ignore[attr-defined]
    assert not any(x.url.host.startswith("copernicus") for x in server.requests)
    X, Y = r.cell_centers()
    assert np.allclose(r.data, base_z(X, Y) + 0.3, atol=1e-3)


def test_far_dem_holes_filled_by_copernicus_and_flagged(tmp_path):
    server = FakeGeoplateforme()
    server.rge_hole = lambda X, Y: X > 550200  # hors France fictif : trou sur ~40 % de l'emprise
    server, client, p = far_provider(tmp_path, server)
    r = p.get_elevation(FAR, 25.0, SurfaceKind.FAR_DEM)
    rge, cop = r.provenance
    assert not rge.fallback_used and 0.3 < rge.nodata_fraction < 0.5
    assert cop.fallback_used and "Copernicus" in cop.source
    notes = " ".join(cop.notes)
    assert "DSM" in notes and "EGM2008" in notes
    assert cop.nodata_fraction == 0.0 and not np.isnan(r.data).any()
    X, Y = r.cell_centers()
    left = X < 550150
    assert np.allclose(r.data[left], (base_z(X, Y) + 0.3)[left], atol=1e-3)  # RGE conservé
    right = X > 550250
    assert 150 < r.data[right].mean() < 400  # altitudes Copernicus plausibles (Haute-Garonne)
    assert sample_opener.urls and sample_opener.urls[0].endswith("N43_00_E001_00_DEM.tif")  # type: ignore[attr-defined]
    # hôtes : Géoplateforme + S3 Copernicus (HEAD + accès GDAL déclaré), tous autorisés
    assert client.hosts_contacted() == {"data.geopf.fr", "copernicus-dem-30m.s3.amazonaws.com"}
    assert client.hosts_contacted() <= ALLOWED_HOSTS


def test_far_dem_total_rgealti_failure_uses_copernicus_only(tmp_path):
    server = FakeGeoplateforme()
    server.xml_layers.add(server.sources.need("far_dem").layer or "")
    server, client, p = far_provider(tmp_path, server)
    r = p.get_elevation(FAR, 25.0, SurfaceKind.FAR_DEM)
    assert len(r.provenance) == 1 and r.provenance[0].fallback_used
    assert "Copernicus" in r.provenance[0].source and not np.isnan(r.data).any()


def test_copernicus_reprojection_matches_sample_values(tmp_path):
    import rasterio

    _, client, _ = make_env(tmp_path)
    from vueterrain.acquisition import load_sources

    prov = CopernicusProvider(load_sources().need("far_dem_fallback"), client, sample_opener)
    g = make_grid(Bbox(549900, 6237600, 550300, 6238000), 30.0)
    data, pv, n = prov.read(g)
    assert n == 1 and pv.fallback_used and not np.isnan(data).any()
    # vérité : lecture directe de l'échantillon aux centres de pixels (L93 -> WGS84)
    X, Y = np.meshgrid(*[np.arange(s) for s in (g.cols, g.rows)])
    xs, ys = g.transform.rc_to_xy(Y, X)
    lon, lat = Transformer.from_crs("EPSG:2154", "EPSG:4326", always_xy=True).transform(xs, ys)
    with rasterio.open(SAMPLE_COP) as ds:
        ref = np.array([v[0] for v in ds.sample(zip(lon.ravel(), lat.ravel(), strict=True))])
    err = np.abs(data.ravel() - ref)
    assert err.mean() < 1.0 and np.percentile(err, 95) < 3.0  # bilinéaire vs plus proche voisin


def test_copernicus_missing_tile_404_leaves_nodata_and_says_so(tmp_path):
    server = FakeGeoplateforme()
    server.copernicus_404 = True  # mer : pas de dalle
    server.rge_hole = lambda X, Y: X > 0  # tout est trou
    server, client, p = far_provider(tmp_path, server)
    r = p.get_elevation(FAR, 25.0, SurfaceKind.FAR_DEM)
    assert np.isnan(r.data).all() and r.nodata_fraction() == 1.0
    cop = r.provenance[-1]
    assert cop.fallback_used and "repli Copernicus impossible" in " ".join(cop.notes)
    assert sample_opener.urls == []  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- Panoramax
L93 = Transformer.from_crs("EPSG:2154", "EPSG:4326", always_xy=True)
SD_BYTES = (ROOT / "data/samples/panoramax_360_sd.jpg").read_bytes()


def feature(fid: str, dx: float, dy: float, *, fov: Any = 360, dims=(5760, 2880), sd=None):  # type: ignore[no-untyped-def]
    lon, lat = L93.transform(550114.3 + dx, 6237783.3 + dy)
    return {
        "type": "Feature",
        "id": fid,
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {
            "datetime": "2025-05-25T12:29:48+00:00",
            "license": "CC-BY-SA-4.0",
            "geovisio:producer": "testeur",
            "view:azimuth": 59,
            "pers:interior_orientation": {
                "field_of_view": fov,
                "sensor_array_dimensions": list(dims),
            },
        },
        "links": [{"rel": "license", "href": "https://creativecommons.org/licenses/by-sa/4.0/"}],
        "assets": {
            "sd": {"href": sd or f"https://panoramax.openstreetmap.fr/derivates/{fid}/sd.jpg"},
            "hd": {"href": f"https://panoramax.openstreetmap.fr/images/{fid}.jpg"},
        },
    }


def pano_client(tmp_path, by_host):  # type: ignore[no-untyped-def]
    log: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        log.append(req)
        if req.url.path.endswith("/search"):
            return httpx.Response(
                200, json={"type": "FeatureCollection", "features": by_host.get(req.url.host, [])}
            )
        if req.url.host == "panoramax.openstreetmap.fr":
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=SD_BYTES)
        return httpx.Response(404)

    client = HttpClient(transport=httpx.MockTransport(handler), sleep=lambda s: None, max_rps=0)
    return log, client, DiskCache(tmp_path)


def test_panoramax_nearest_360_filters_and_downloads(tmp_path):
    feats = [
        feature("plat", 100, 0, fov=70, dims=(4000, 3000)),  # pas 360°
        feature("loin", 5000, 0),  # hors rayon
        feature("b", 800, 0),
        feature("a", 300, 400),  # 500 m : la plus proche
        feature("ratio", 1200, 0, fov=None, dims=(4096, 2048)),  # 360° par ratio 2:1
        feature("autre-hote", 50, 0, sd="https://example.com/sd.jpg"),  # hôte non autorisé : ignoré
    ]
    log, client, cache = pano_client(tmp_path, {"api.panoramax.xyz": feats})
    r = find_nearest_360(550114.3, 6237783.3, 2000.0, client=client, cache=cache)
    assert r is not None and r.id == "a" and r.distance_m == pytest.approx(500.0, abs=2.0)
    assert r.license == "CC-BY-SA-4.0" and "CC-BY-SA" in r.attribution
    assert r.license_url and r.producer == "testeur" and r.size == (5760, 2880)
    assert r.path.read_bytes() == SD_BYTES
    assert client.hosts_contacted() == {"api.panoramax.xyz", "panoramax.openstreetmap.fr"}
    # 2e appel : tout vient du cache
    n = client.request_count
    assert find_nearest_360(550114.3, 6237783.3, 2000.0, client=client, cache=cache).id == "a"  # type: ignore[union-attr]
    assert client.request_count == n


def test_panoramax_ratio_2_1_accepted_and_alt_api_used_second(tmp_path):
    log, client, cache = pano_client(
        tmp_path, {"panoramax.ign.fr": [feature("r", 100, 0, fov=None, dims=(4096, 2048))]}
    )
    r = find_nearest_360(550114.3, 6237783.3, 1000.0, client=client, cache=cache)
    assert r is not None and r.id == "r" and r.api.startswith("https://panoramax.ign.fr")
    hosts = [q.url.host for q in log if q.url.path.endswith("/search")]
    assert hosts == ["api.panoramax.xyz", "panoramax.ign.fr"]  # xyz d'abord


def test_panoramax_none_when_no_photo_is_normal(tmp_path):
    _, client, cache = pano_client(tmp_path, {})
    assert find_nearest_360(550114.3, 6237783.3, 500.0, client=client, cache=cache) is None


def test_panoramax_all_apis_down_is_an_error(tmp_path):
    client = HttpClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(503)),
        sleep=lambda s: None,
        max_rps=0,
        max_retries=1,
    )
    with pytest.raises(AcquisitionError, match="Panoramax indisponible"):
        find_nearest_360(550114.3, 6237783.3, 500.0, client=client, cache=DiskCache(tmp_path))


# --------------------------------------------------------------------------- cache Copernicus
class CountingOpener:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls = 0
        self.error = error

    @contextlib.contextmanager
    def __call__(self, url: str):  # type: ignore[no-untyped-def]
        import rasterio

        self.calls += 1
        if self.error:
            raise self.error
        with rasterio.open(SAMPLE_COP) as ds:
            yield ds


def refusing_client() -> HttpClient:
    def refuse(req: httpx.Request) -> httpx.Response:
        raise AssertionError(f"requête réseau interdite : {req.url}")

    return HttpClient(transport=httpx.MockTransport(refuse), sleep=lambda s: None, max_rps=0)


def test_copernicus_fallback_is_cached_offline_replay_identical(tmp_path):
    from vueterrain.acquisition import acquire

    server = FakeGeoplateforme()
    server.rge_hole = lambda X, Y: X > 550200
    server, client, cache = make_env(tmp_path, server)
    kw = dict(far_radius_m=500.0, mid_radius_m=0, far_resolution=25.0, with_ortho=False)
    first = acquire(BBOX_NEAR, sources=server.sources, client=client, cache=cache, **kw)  # type: ignore[arg-type]
    far1 = first.scene.far_dem
    assert far1 is not None and len(far1.provenance) == 2  # RGE ALTI + Copernicus
    assert any(r.method == "GDAL" for r in client.requests)  # accès GDAL comptés
    assert any(r.method == "HEAD" for r in client.requests)
    # rejeu : transport qui refuse tout ET opener GDAL qui lève
    from vueterrain.acquisition import GeoplateformeElevationProvider
    from vueterrain.acquisition.cache import DiskCache

    offline = refusing_client()
    cache2 = DiskCache(str(tmp_path))
    p = GeoplateformeElevationProvider(
        server.sources, offline, cache2, copernicus_opener=CountingOpener(RuntimeError("GDAL"))
    )
    far2 = p.get_far_dem(far1.bbox.buffer(-12.5), 25.0)  # même grille cible
    assert far2.shape == far1.shape and far2.transform == far1.transform
    assert np.array_equal(far2.data, far1.data, equal_nan=True)
    assert offline.request_count == 0 and not np.isnan(far2.data).any()
    assert far2.provenance[1].fallback_used and "EGM2008" in " ".join(far2.provenance[1].notes)


def test_copernicus_head_404_is_cached(tmp_path):
    server = FakeGeoplateforme()
    server.copernicus_404 = True
    server.rge_hole = lambda X, Y: X > 0
    server, client, p = far_provider(tmp_path, server)
    p.get_elevation(FAR, 25.0, SurfaceKind.FAR_DEM)
    heads = sum(r.method == "HEAD" for r in client.requests)
    assert heads >= 1
    p.get_elevation(FAR, 25.0, SurfaceKind.FAR_DEM)
    assert sum(r.method == "HEAD" for r in client.requests) == heads  # 404 mis en cache


def test_gdal_error_becomes_acquisition_error_and_scene_survives(tmp_path):
    from rasterio.errors import RasterioIOError

    from vueterrain.acquisition import acquire

    server = FakeGeoplateforme()
    server.rge_hole = lambda X, Y: X > 550200
    server, client, cache = make_env(tmp_path, server)
    # 1) au niveau du fournisseur de repli : AcquisitionError
    need = server.sources.need("far_dem_fallback")
    cop = CopernicusProvider(need, client, CountingOpener(RasterioIOError("HTTP 503")), cache)
    with pytest.raises(AcquisitionError, match="lecture Copernicus impossible"):
        cop.read(make_grid(FAR, 25.0))
    # 2) acquire() ne plante pas : relief lointain RGE ALTI avec trous, repli consigné
    import vueterrain.acquisition.geoplateforme as gp

    orig = gp.CopernicusProvider

    def broken(need, client, opener, cache):  # type: ignore[no-untyped-def]
        return orig(need, client, CountingOpener(RasterioIOError("timeout")), cache)

    gp.CopernicusProvider = broken  # type: ignore[assignment,misc]
    try:
        res = acquire(
            BBOX_NEAR,
            far_radius_m=500.0,
            mid_radius_m=0,
            far_resolution=25.0,
            with_ortho=False,
            sources=server.sources,
            client=client,
            cache=cache,
        )
    finally:
        gp.CopernicusProvider = orig  # type: ignore[misc]
    far = res.scene.far_dem
    assert far is not None and far.nodata_fraction() > 0.3
    assert "repli Copernicus impossible" in " ".join(n for p in far.provenance for n in p.notes)


# --------------------------------------------------------------------------- Panoramax (suite)
def test_panoramax_redirect_out_of_whitelist_skips_to_next_candidate(tmp_path):
    feats = [feature("a", 100, 0), feature("b", 400, 0)]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/search"):
            return httpx.Response(200, json={"features": feats})
        if "/a/" in req.url.path and req.url.host == "panoramax.openstreetmap.fr":
            return httpx.Response(302, headers={"location": "https://ovh.example.net/a.jpg"})
        return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=SD_BYTES)

    client = HttpClient(transport=httpx.MockTransport(handler), sleep=lambda s: None, max_rps=0)
    warnings: list[str] = []
    r = find_nearest_360(
        550114.3, 6237783.3, 2000.0, client=client, cache=DiskCache(tmp_path), warnings=warnings
    )
    assert r is not None and r.id == "b"
    assert len(warnings) == 1 and "1 photo(s) 360° écartée(s)" in warnings[0]
    assert "ovh.example.net" not in client.hosts_contacted()


def test_panoramax_search_cache_key_keeps_6_decimals():
    k1 = DiskCache.make_key("STAC", "search", (1.1561001, 43.2235, 1.2, 43.3), 0.0, "json")
    k2 = DiskCache.make_key("STAC", "search", (1.1561009, 43.2235, 1.2, 43.3), 0.0, "json")
    k3 = DiskCache.make_key("STAC", "search", (1.1561004, 43.2235, 1.2, 43.3), 0.0, "json")
    assert k1 != k2 and k1 == k3


def test_panoramax_garbage_search_not_cached(tmp_path):
    client = HttpClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>oups</html>")),
        sleep=lambda s: None,
        max_rps=0,
    )
    cache = DiskCache(tmp_path)
    with pytest.raises(AcquisitionError):
        find_nearest_360(550114.3, 6237783.3, 500.0, client=client, cache=cache)
    assert cache.size_bytes() == 0


def test_panoramax_all_assets_refused_is_bounded_cached_and_offline_replay_fast(tmp_path):
    """Régression Lille : 30 candidats, tous redirigés hors liste blanche."""
    import time

    feats = [feature(f"p{i}", 100 + 10 * i, 0) for i in range(30)]
    assets = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/search"):
            return httpx.Response(200, json={"features": feats})
        assets.append(req.url)
        return httpx.Response(302, headers={"location": "https://ovh.example.net/x.jpg"})

    client = HttpClient(transport=httpx.MockTransport(handler), sleep=lambda s: None, max_rps=0)
    cache = DiskCache(tmp_path)
    warnings: list[str] = []
    r = find_nearest_360(
        550114.3, 6237783.3, 2000.0, client=client, cache=cache, warnings=warnings, max_candidates=5
    )
    assert r is None and len(assets) == 5  # au plus N candidats (par API)
    assert client.request_count <= 2 + 5 * 2  # 2 recherches + 5 assets, bornés
    assert len(warnings) == 1  # une seule ligne résumée
    # 2e lancement hors ligne : transport en panne, 0 tentative, rapide
    calls = []

    def down(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        raise httpx.ConnectError("réseau absent")

    offline = HttpClient(transport=httpx.MockTransport(down), max_retries=4)
    t0 = time.perf_counter()
    w2: list[str] = []
    r2 = find_nearest_360(
        550114.3, 6237783.3, 2000.0, client=offline, cache=cache, warnings=w2, max_candidates=5
    )
    assert r2 is None and not calls and offline.request_count == 0
    assert time.perf_counter() - t0 < 2.0 and len(w2) == 1


def test_panoramax_network_down_stops_at_first_transport_error(tmp_path):
    from vueterrain.acquisition import NetworkUnavailableError

    calls = []

    def down(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        raise httpx.ConnectError("réseau absent")

    client = HttpClient(
        transport=httpx.MockTransport(down), sleep=lambda s: None, max_rps=0, max_retries=2
    )
    with pytest.raises(NetworkUnavailableError):
        find_nearest_360(550114.3, 6237783.3, 2000.0, client=client, cache=DiskCache(tmp_path))
    assert len(calls) == 3  # une seule requête (3 tentatives), pas de 2e API
