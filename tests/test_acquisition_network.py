"""Tests réseau (services réels) : `uv run pytest -m network -s`."""

from __future__ import annotations

import io
import json
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
from PIL import Image

from vueterrain.acquisition import (
    ALLOWED_HOSTS,
    DiskCache,
    GeoplateformeElevationProvider,
    GeoplateformeOrthoProvider,
    HttpClient,
    acquire,
    find_nearest_360,
    load_sources,
)
from vueterrain.domain import Bbox, SurfaceKind

pytestmark = pytest.mark.network

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "data/samples"
SOURCES = load_sources()
TEST_BBOX = Bbox(*SOURCES.test_zone_bbox)
LILLE_BBOX = Bbox(*SOURCES.fallback_zone_bbox)
MANIFEST = json.loads((SAMPLES / "manifest.json").read_text())


@pytest.fixture(scope="module")
def net(tmp_path_factory: pytest.TempPathFactory):  # type: ignore[no-untyped-def]
    """Client réel partagé + cache vierge (le 1er test le remplit)."""
    client = HttpClient()
    cache = DiskCache(tmp_path_factory.mktemp("vt_cache"))
    yield client, cache
    print(
        f"\n[réseau] {client.request_count} requêtes, hôtes={sorted(client.hosts_contacted())}, "
        f"cache={cache.size_bytes() / 1e6:.2f} Mo, hits={cache.stats.hits}, "
        f"misses={cache.stats.misses}"
    )
    client.close()


def window_of(raster, bbox_tuple):  # type: ignore[no-untyped-def]
    return raster.window(Bbox(*bbox_tuple)).data


def test_test_zone_full_acquisition_then_cached(net):  # type: ignore[no-untyped-def]
    client, cache = net
    t0 = time.perf_counter()
    res = acquire(
        TEST_BBOX,
        viewpoints_xy=[(550114.3, 6237783.3)],
        far_radius_m=5000.0,
        client=client,
        cache=cache,
    )
    t1 = time.perf_counter() - t0
    s = res.scene
    assert s.dtm.res == 0.5 and s.dsm.res == 0.5
    assert s.dtm.nodata_fraction() == 0.0 and s.dsm.nodata_fraction() == 0.0
    assert float(np.nanmin(s.dtm.data)) >= 300.0 and float(np.nanmax(s.dsm.data)) <= 330.0
    assert (s.dsm.data >= s.dtm.data - 0.01).mean() > 0.99
    assert not any(p.fallback_used for p in s.dtm.provenance)
    assert s.ortho is not None and s.ortho.data.dtype == np.uint8 and s.ortho.data.shape[2] == 3
    assert s.far_dem is not None and s.far_dem.res == 25.0 and s.far_dem.nodata_fraction() == 0.0
    assert res.hosts_contacted <= ALLOWED_HOSTS
    n_req = client.request_count

    # 2e lancement, client neuf (nouveau processus simulé) : 0 requête réseau
    def refuse(req: httpx.Request) -> httpx.Response:
        raise AssertionError(f"requête réseau interdite au 2e lancement : {req.url}")

    client2 = HttpClient(transport=httpx.MockTransport(refuse))
    t0 = time.perf_counter()
    res2 = acquire(
        TEST_BBOX,
        viewpoints_xy=[(550114.3, 6237783.3)],
        far_radius_m=5000.0,
        client=client2,
        cache=cache,
    )
    t2 = time.perf_counter() - t0
    assert client2.request_count == 0 and res2.cache_misses == 0
    assert np.array_equal(res2.scene.dtm.data, s.dtm.data)
    print(
        f"\n[zone test] 1er lancement {t1:.1f} s ({n_req} requêtes), "
        f"2e lancement {t2:.2f} s (0 requête), cache {cache.size_bytes() / 1e6:.2f} Mo"
    )


def test_fallback_zone_lille_reports_rgealti(net):  # type: ignore[no-untyped-def]
    client, cache = net
    p = GeoplateformeElevationProvider(client=client, cache=cache)
    dtm = p.get_elevation(LILLE_BBOX, 0.5, SurfaceKind.DTM)
    assert dtm.nodata_fraction() == 0.0
    assert any(pv.fallback_used for pv in dtm.provenance)
    assert any("pas de LiDAR HD" in n for pv in dtm.provenance for n in pv.notes)
    assert float(np.nanmin(dtm.data)) > 14.0 and float(np.nanmax(dtm.data)) < 22.0
    dsm = p.get_elevation(LILLE_BBOX, 0.5, SurfaceKind.DSM)
    assert any("sursol inconnu" in n for pv in dsm.provenance for n in pv.notes)
    assert np.array_equal(dsm.data, dtm.data)


def test_samples_match_module_downloads(net):  # type: ignore[no-untyped-def]
    client, cache = net
    p = GeoplateformeElevationProvider(client=client, cache=cache)
    checks = {
        "dtm_lidar_0m5.bil": lambda: p.get_elevation(TEST_BBOX, 0.5, SurfaceKind.DTM),
        "dsm_lidar_0m5.bil": lambda: p.get_elevation(TEST_BBOX, 0.5, SurfaceKind.DSM),
        "dtm_rgealti_1m.bil": lambda: p.get_far_dem(TEST_BBOX, 1.0),
        "fallback_rgealti_1m.bil": lambda: p.get_elevation(LILLE_BBOX, 1.0, SurfaceKind.DTM),
    }
    for name, make in checks.items():
        m = MANIFEST[name]
        w, h = m["size_px"]
        ref = np.frombuffer((SAMPLES / name).read_bytes(), "<f4").reshape(h, w)
        got = window_of(make(), m["bbox_l93"])
        assert got.shape == ref.shape, name
        assert np.allclose(got, ref, atol=1e-4), (name, float(np.nanmax(np.abs(got - ref))))
    # la même fenêtre via GeoTIFF serveur (crs_override) donne les mêmes valeurs
    ptif = GeoplateformeElevationProvider(client=client, cache=cache, use_geotiff=True)
    m = MANIFEST["dtm_lidar_0m5.bil"]
    got = window_of(ptif.get_elevation(TEST_BBOX, 0.5, SurfaceKind.DTM), m["bbox_l93"])
    ref = np.frombuffer((SAMPLES / "dtm_lidar_0m5.bil").read_bytes(), "<f4").reshape(400, 400)
    assert np.allclose(got, ref, atol=1e-4)
    # ortho : mêmes pixels que l'échantillon (JPEG décodé)
    o = GeoplateformeOrthoProvider(client=client, cache=cache).get_ortho(TEST_BBOX, 0.2)
    ref_img = np.asarray(
        Image.open(io.BytesIO((SAMPLES / "ortho_20cm.jpg").read_bytes())).convert("RGB")
    )
    assert o.data.shape == ref_img.shape
    assert np.abs(o.data.astype(int) - ref_img.astype(int)).mean() < 1.0


def test_copernicus_real_read_matches_sample_and_rgealti(net):  # type: ignore[no-untyped-def]
    import rasterio

    client, cache = net
    from vueterrain.acquisition.copernicus import CopernicusProvider
    from vueterrain.acquisition.grid import make_grid

    g = make_grid(Bbox(549400, 6237100, 550800, 6238500), 30.0)
    data, prov, n = CopernicusProvider(SOURCES.need("far_dem_fallback"), client).read(g)
    assert n == 1 and not np.isnan(data).any() and "EGM2008" in " ".join(prov.notes)
    with rasterio.open(SAMPLES / "copernicus_glo30_200px.tif") as ds:
        v = float(next(ds.sample([(1.156199, 43.223504)]))[0])
    from vueterrain.domain import GeoTransform, Raster

    got = float(Raster(data, GeoTransform(g.x0, g.y0, g.res)).sample(550114.3, 6237783.3)[0])
    assert abs(got - v) < 3.0, (got, v)
    assert client.hosts_contacted() <= ALLOWED_HOSTS


def test_panoramax_real(net):  # type: ignore[no-untyped-def]
    client, cache = net
    assert find_nearest_360(550114.3, 6237783.3, 200.0, client=client, cache=cache) is None
    r = find_nearest_360(550114.3, 6237783.3, 8000.0, client=client, cache=cache)
    if r is None:  # la couverture Panoramax évolue : cas normal, pas une erreur
        pytest.skip("aucune photo 360° dans 8 km actuellement")
    assert r.license and r.path.exists() and r.path.stat().st_size > 10_000
    img = Image.open(r.path)
    assert abs(img.size[0] / img.size[1] - 2.0) < 0.05
    assert r.distance_m <= 8000.0


def test_all_hosts_contacted_are_whitelisted(net):  # type: ignore[no-untyped-def]
    client, _ = net
    assert client.hosts_contacted(), "les tests précédents doivent avoir contacté le réseau"
    assert client.hosts_contacted() <= ALLOWED_HOSTS
    assert all(r.host in ALLOWED_HOSTS for r in client.requests)


def test_lidar_rgealti_boundary_has_no_wall(net):  # type: ignore[no-untyped-def]
    """Bbox à cheval sur la limite de couverture LiDAR HD : biais corrigé, raccord fondu."""
    from vueterrain.acquisition.grid import make_grid

    client, cache = net
    bbox = Bbox(725000, 7032800, 725200, 7033200)
    p = GeoplateformeElevationProvider(client=client, cache=cache)
    r = p.get_elevation(bbox, 0.5, SurfaceKind.DTM)
    lidar, _ = p._lidar("dtm_near", make_grid(bbox, 0.5), None)
    assert lidar is not None
    holes = np.isnan(lidar)
    assert 0.05 < holes.mean() < 0.95, "la bbox doit être à cheval sur la limite"
    assert np.array_equal(r.data[~holes], lidar[~holes])  # LiDAR valide inchangé
    assert not np.isnan(r.data).any()
    jumps = []
    for dr, dc in ((0, 1), (1, 0)):
        h0 = holes[: holes.shape[0] - dr, : holes.shape[1] - dc]
        h1 = holes[dr:, dc:]
        d = np.abs(r.data[: r.data.shape[0] - dr, : r.data.shape[1] - dc] - r.data[dr:, dc:])
        jumps.append(d[h0 != h1])
    jump = float(np.concatenate(jumps).max())
    notes = " ".join(n for pv in r.provenance for n in pv.notes)
    assert "biais médian LiDAR−RGE" in notes and "écart-type" in notes and "fondu sur 10 m" in notes
    print(f"\n[frontière] saut résiduel max {jump:.2f} m ; {notes[-170:]}")
    assert jump < 0.3


def test_lille_far_relief_copernicus_cached_offline(net):  # type: ignore[no-untyped-def]
    """Paramètres par défaut sur Lille : Copernicus comble le relief lointain (hors France), puis
    le rejeu hors ligne (transport refusant tout) redonne exactement la même scène."""
    client, cache = net
    t0 = time.perf_counter()
    first = acquire(LILLE_BBOX, with_ortho=False, client=client, cache=cache)
    t1 = time.perf_counter() - t0
    far = first.scene.far_dem
    assert far is not None
    cop = [p for p in far.provenance if "Copernicus" in p.source]
    print(f"\n[Lille far] {t1:.1f} s, Copernicus: {bool(cop)}, NaN={far.nodata_fraction():.2%}")

    def refuse(req: httpx.Request) -> httpx.Response:
        raise AssertionError(f"requête réseau interdite : {req.url}")

    offline = HttpClient(transport=httpx.MockTransport(refuse))
    t0 = time.perf_counter()
    second = acquire(LILLE_BBOX, with_ortho=False, client=offline, cache=cache)
    t2 = time.perf_counter() - t0
    assert offline.request_count == 0 and second.hosts_contacted == set()
    assert np.array_equal(second.scene.far_dem.data, far.data, equal_nan=True)  # type: ignore[union-attr]
    assert np.array_equal(second.scene.dtm.data, first.scene.dtm.data, equal_nan=True)
    print(f"[Lille far] rejeu hors ligne {t2:.2f} s")


def test_mid_ring_test_zone_cold_then_offline(tmp_path):  # type: ignore[no-untyped-def]
    """Anneau intermédiaire de 2 km (MNS LiDAR 1 m -> 5 m par maximum) : temps et volume."""
    cache = DiskCache(tmp_path)
    client = HttpClient()
    p = GeoplateformeElevationProvider(client=client, cache=cache)
    ring = TEST_BBOX.buffer(2000.0)
    t0 = time.perf_counter()
    mid = p.get_mid_dem(ring, 5.0, "dsm")
    cold = time.perf_counter() - t0
    mb = cache.size_bytes() / 1e6
    assert mid.res == 5.0 and mid.nodata_fraction() == 0.0
    assert mid.bbox.xmin <= ring.xmin and mid.bbox.ymax >= ring.ymax
    # la canopée n'est pas lissée : le maximum de l'échantillon proche est conservé (±3 m)
    nat = p.get_elevation(TEST_BBOX, 0.5, SurfaceKind.DSM)
    win = mid.window(TEST_BBOX)
    assert float(np.nanmax(win.data)) >= float(np.nanmax(nat.data)) - 3.0

    def refuse(req: httpx.Request) -> httpx.Response:
        raise AssertionError(f"requête interdite : {req.url}")

    offline = HttpClient(transport=httpx.MockTransport(refuse))
    t0 = time.perf_counter()
    mid2 = GeoplateformeElevationProvider(client=offline, cache=cache).get_mid_dem(ring, 5.0, "dsm")
    hot = time.perf_counter() - t0
    assert offline.request_count == 0 and np.array_equal(mid2.data, mid.data, equal_nan=True)
    notes = " ".join(n for pv in mid.provenance for n in pv.notes)
    print(
        f"\n[anneau 2 km] {mid.shape} px, à froid {cold:.1f} s, cache {mb:.1f} Mo ; "
        f"à chaud {hot:.2f} s ; {notes[-120:]}"
    )


def test_mid_ortho_test_zone_non_empty(tmp_path):  # type: ignore[no-untyped-def]
    import time

    client, cache = HttpClient(), DiskCache(tmp_path)
    t0 = time.perf_counter()
    res = acquire(
        TEST_BBOX,
        far_radius_m=0,
        mid_radius_m=2000.0,
        mid_surface="dtm",
        client=client,
        cache=cache,
    )
    mo = res.scene.mid_ortho
    assert mo is not None and mo.res == 2.0 and mo.data.shape[0] >= 2000
    assert float((mo.data.sum(axis=2) > 0).mean()) > 0.9
    assert res.hosts_contacted <= {"data.geopf.fr"}
    print(f"\n[ortho anneau] {mo.shape} px, {time.perf_counter() - t0:.1f} s")
    client.close()
