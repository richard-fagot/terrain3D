"""Tests hors réseau des fournisseurs Géoplateforme (serveur simulé, MockTransport)."""

from __future__ import annotations

import contextlib
from pathlib import Path

import numpy as np
import pytest

from tests.test_acquisition_fakes import FakeGeoplateforme, base_z, make_env, make_sources
from vueterrain.acquisition import (
    ALLOWED_HOSTS,
    AcquisitionError,
    GeoplateformeElevationProvider,
    GeoplateformeOrthoProvider,
    ServiceExceptionError,
    acquire,
    acquire_scene,
)
from vueterrain.domain import Bbox, SurfaceKind
from vueterrain.domain.protocols import ElevationProvider, OrthoProvider

BBOX = Bbox(550000, 6237700, 550200, 6237900)
ROOT = Path(__file__).resolve().parents[1]


def provider(tmp_path, server=None, sources=None, **kw):  # type: ignore[no-untyped-def]
    server, client, cache = make_env(tmp_path, server)
    p = GeoplateformeElevationProvider(sources or server.sources, client, cache, **kw)
    return server, client, cache, p


def truth(r):  # type: ignore[no-untyped-def]
    X, Y = r.cell_centers()
    return base_z(X, Y).astype(np.float32)


def test_protocols_implemented(tmp_path):
    _, client, cache, p = provider(tmp_path)
    assert isinstance(p, ElevationProvider)
    assert isinstance(GeoplateformeOrthoProvider(client=client, cache=cache), OrthoProvider)


def test_lidar_native_single_tile_exact(tmp_path):
    server, client, cache, p = provider(tmp_path)
    r = p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    assert r.data.dtype == np.float32 and r.shape == (401, 401) and r.res == 0.5
    assert r.crs == "EPSG:2154"
    snap = BBOX.snap(0.5)
    assert r.bbox.xmin <= snap.xmin and r.bbox.ymax >= snap.ymax
    assert np.array_equal(r.data, truth(r))
    prov = r.provenance[0]
    assert not prov.fallback_used and prov.nodata_fraction == 0.0
    assert "égalité exacte" in " ".join(prov.notes)
    assert prov.license and prov.attribution.startswith("© IGN")


def test_geotiff_variant_equals_bil_and_ignores_unknown_crs(tmp_path):
    """GeoTIFF serveur (WKT « unknown », EPSG None) : mêmes valeurs que le BIL, CRS imposé."""
    server = FakeGeoplateforme()
    _, _, _, p_bil = provider(tmp_path / "a", server)
    _, _, _, p_tif = provider(tmp_path / "b", server, use_geotiff=True)
    a = p_bil.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    b = p_tif.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    assert np.array_equal(a.data, b.data) and b.crs == "EPSG:2154"
    assert any("image/geotiff" in str(r.url).replace("%2F", "/") for r in server.requests)


def test_truncated_response_does_not_poison_cache(tmp_path):
    server = FakeGeoplateforme()
    server.truncate = True
    _, client, cache, p = provider(tmp_path, server)
    with pytest.raises(AcquisitionError, match="BIL"):
        p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    layer_files = [f for f in cache.root.rglob("*.bin") if f.stat().st_size > 100_000]
    assert not layer_files  # rien d'invalide n'a été écrit
    server.truncate = False
    r = p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    assert np.array_equal(r.data, truth(r))
    # une entrée déjà corrompue dans le cache est ignorée puis re-téléchargée
    for f in cache.root.rglob("*.bin"):
        if f.stat().st_size > 100_000:
            f.write_bytes(b"garbage")
    r2 = p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    assert np.array_equal(r2.data, r.data)


def test_boundary_bias_corrected_and_blended_without_wall(tmp_path):
    """RGE biaisé de +1.4 m avec un résidu local : pas de mur à la limite LiDAR/RGE."""
    server = FakeGeoplateforme()
    server.lidar_hole = lambda X, Y: X > 550100

    def rge_bias(z, X, Y):  # type: ignore[no-untyped-def]
        z += 1.1 + 0.4 * np.sin(X / 7.0)  # biais 1.1 (+0.3 déjà là) + ondulation locale

    server.rge_mixed = rge_bias
    _, _, _, p = provider(tmp_path, server)
    r = p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    X, Y = r.cell_centers()
    hole = X > 550100
    lid = truth(r)
    assert np.array_equal(r.data[~hole], lid[~hole])  # LiDAR valide jamais modifié
    # saut à la limite : sans correction il vaudrait 1.4 ± 0.4 m
    j = int(np.argmax(hole[0]))
    jump = np.abs(r.data[:, j] - r.data[:, j - 1])
    assert jump.max() < 0.3
    # loin de la limite : RGE + biais médian (fondu terminé), sans mur
    far = X > 550100 + 15
    resid = r.data[far] - (lid[far] + 0.4 * np.sin(X[far] / 7.0))
    assert abs(float(np.median(resid))) < 0.4  # borné par l'amplitude de l'ondulation locale
    notes = " ".join(n for pv in r.provenance for n in pv.notes)
    assert (
        "biais médian LiDAR−RGE -1." in notes
        and "écart-type" in notes
        and "fondu sur 10 m" in notes
    )


def test_multi_tile_assembly_has_no_seam(tmp_path):
    sources = make_sources(tile_px=64)
    server, client, cache, p = provider(tmp_path, sources=sources)
    r = p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    n_getmap = server.count("wms-r")
    assert n_getmap == 7 * 7 == 49  # 401 px en tuiles de 64
    assert np.array_equal(r.data, truth(r))  # identique à la vérité terrain
    # continuité aux jointures : pas de saut > gradient local (0.02*0.5 m/px)
    for j in (64, 128, 192, 256, 320, 384):
        assert np.abs(r.data[:, j] - r.data[:, j - 1]).max() < 0.02
        assert np.abs(r.data[j, :] - r.data[j - 1, :]).max() < 0.02
    # chaque requête respecte ≤ 2048 px et la grille alignée
    for req in server.requests:
        q = dict(req.url.params)
        if "WIDTH" in q:
            assert int(q["WIDTH"]) <= 64 and int(q["HEIGHT"]) <= 64


def test_default_tiles_are_at_most_2048_px(tmp_path):
    server, client, cache, p = provider(tmp_path)
    r = p.get_elevation(Bbox(550000, 6237700, 551200, 6237800), 0.5, SurfaceKind.DTM)
    assert r.shape[1] == 2401  # > 2048 -> 2 tuiles
    sizes = [
        (int(q["WIDTH"]), int(q["HEIGHT"]))
        for req in server.requests
        if "WIDTH" in (q := dict(req.url.params))
    ]
    assert len(sizes) == 2 and all(w <= 2048 and h <= 2048 for w, h in sizes)
    assert np.array_equal(r.data, truth(r))


def test_native_nodata_exact_and_real_deep_value_kept(tmp_path):
    server = FakeGeoplateforme()
    server.quarry = lambda X, Y: (X > 550050) & (X < 550080) & (Y > 6237750) & (Y < 6237780)
    server.lidar_hole = lambda X, Y: (X > 550150) & (Y > 6237850)
    _, client, cache, p = provider(tmp_path, server)
    r = p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    X, Y = r.cell_centers()
    q = (X > 550050) & (X < 550080) & (Y > 6237750) & (Y < 6237780)
    hole = (X > 550150) & (Y > 6237850)
    # vraie valeur -12 m conservée en LiDAR natif (pas de seuil -10 m)
    assert np.all(r.data[q & ~hole] == -12.0)
    # trous comblés par RGE ALTI corrigé du biais (-0.3 m) = terrain exact (terrain linéaire)
    expected = base_z(X, Y).astype(np.float32)
    assert np.allclose(r.data[hole], expected[hole], atol=1e-3)
    # hors trou : LiDAR inchangé
    assert np.array_equal(r.data[~hole & ~q], truth(r)[~hole & ~q])
    assert not np.isnan(r.data).any()


def test_hole_fallback_only_in_holes_with_provenance(tmp_path):
    server = FakeGeoplateforme()
    server.lidar_hole = lambda X, Y: (X > 550100) & (Y < 6237750)
    _, client, cache, p = provider(tmp_path, server)
    r = p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    lidar, rge = r.provenance
    assert lidar.fallback_used and rge.fallback_used
    assert 0.1 < lidar.nodata_fraction < 0.15  # ≈ 1/8 de l'emprise
    assert rge.nodata_fraction == 0.0
    assert "RGE ALTI" in rge.layer or rge.layer == server.sources.need("dtm_fallback").layer
    assert any("comblés" in n for n in lidar.notes)
    X, Y = r.cell_centers()
    hole = (X > 550100) & (Y < 6237750)
    assert np.allclose(r.data[hole], base_z(X, Y)[hole], atol=1e-3)  # biais -0.3 m corrigé
    assert np.array_equal(r.data[~hole], truth(r)[~hole])  # LiDAR valide jamais modifié
    assert any("biais médian LiDAR−RGE -0.30 m" in n for n in rge.notes)


def test_no_lidar_tile_falls_back_to_rgealti_whole_area(tmp_path):
    server = FakeGeoplateforme()
    server.lidar_present = False
    _, client, cache, p = provider(tmp_path, server)
    r = p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    assert len(r.provenance) == 1
    pv = r.provenance[0]
    assert pv.fallback_used and pv.layer == server.sources.need("dtm_fallback").layer
    assert any("pas de LiDAR HD" in n for n in pv.notes)
    assert r.res == 0.5 and r.shape == (401, 401)
    X, Y = r.cell_centers()
    inner = (X > 550003) & (X < 550197) & (Y > 6237703) & (Y < 6237897)
    assert np.allclose(r.data[inner], (base_z(X, Y) + 0.3)[inner], atol=1e-3)
    assert server.count(server.sources.need("dtm_near").layer or "?") == 0  # LiDAR jamais requêté


def test_rgealti_native_resolution_direct_no_resampling(tmp_path):
    server = FakeGeoplateforme()
    server.lidar_present = False
    _, _, _, p = provider(tmp_path, server)
    r = p.get_elevation(BBOX, 1.0, SurfaceKind.DTM)
    assert r.res == 1.0
    assert np.array_equal(r.data, (truth(r) + 0.3).astype(np.float32))
    assert not any("rééchantillonné" in n for n in r.provenance[0].notes)


def test_dsm_absent_returns_dtm_with_explicit_warning(tmp_path):
    server = FakeGeoplateforme()
    server.lidar_present = False
    _, _, _, p = provider(tmp_path, server)
    dtm = p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    dsm = p.get_elevation(BBOX, 0.5, SurfaceKind.DSM)
    assert np.array_equal(dsm.data, dtm.data) and dsm.transform == dtm.transform
    notes = " ".join(n for pv in dsm.provenance for n in pv.notes)
    assert "sursol inconnu" in notes
    assert dsm.provenance[0].fallback_used and dsm.provenance[0].nodata_fraction == 1.0


def test_dsm_normal_and_same_grid_as_dtm(tmp_path):
    _, _, _, p = provider(tmp_path)
    dtm = p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    dsm = p.get_elevation(BBOX, 0.5, SurfaceKind.DSM)
    assert dsm.transform == dtm.transform and dsm.shape == dtm.shape
    assert np.allclose(dsm.data - dtm.data, 5.0)


def test_dsm_partial_holes_filled_by_dtm_with_note(tmp_path):
    server = FakeGeoplateforme()
    layer_dsm = server.sources.need("dsm_near").layer
    orig = server._getmap

    def getmap(q):  # type: ignore[no-untyped-def]
        server.lidar_hole = (
            (lambda X, Y: (X > 550150) & (Y > 6237850)) if q["LAYERS"] == layer_dsm else None
        )
        return orig(q)

    server._getmap = getmap  # type: ignore[method-assign]
    _, _, _, p = provider(tmp_path, server)
    dsm = p.get_elevation(BBOX, 0.5, SurfaceKind.DSM)
    assert not np.isnan(dsm.data).any()
    assert dsm.provenance[0].fallback_used
    assert any("sursol inconnu" in n for n in dsm.provenance[0].notes)


def test_coarse_rgealti_masks_interpolated_values_with_source_resolution(tmp_path):
    """Source 5 m demandée à 1 m : dilatation de 5 px autour du nodata et des valeurs mixtes."""
    server = FakeGeoplateforme()
    server.lidar_present = False
    server.rge_resolution_label = "5 m"
    server.rge_hole = lambda X, Y: (np.abs(X - 550100) < 3) & (np.abs(Y - 6237800) < 3)

    def mixed(z, X, Y):  # type: ignore[no-untyped-def]
        ring = (np.abs(X - 550100) < 4) & (np.abs(Y - 6237800) < 4) & (z > -1000)
        z[ring] = -60.0 + 0 * z[ring]  # valeurs interpolées plausibles (< valid_min_m)
        z[(np.abs(X - 550150) < 1) & (np.abs(Y - 6237760) < 1)] = -4.0  # polder réel, loin

    server.rge_mixed = mixed
    _, _, _, p = provider(tmp_path, server)
    r = p.get_elevation(BBOX, 1.0, SurfaceKind.DTM)
    X, Y = r.cell_centers()
    core = (np.abs(X - 550100) < 4) & (np.abs(Y - 6237800) < 4)
    assert np.isnan(r.data[core]).all()
    # dilatation : 5 px autour du bloc contaminé (|dx| < 4 -> jusqu'à ~9 m)
    halo = (np.abs(X - 550100) < 8.5) & (np.abs(Y - 6237800) < 8.5)
    assert np.isnan(r.data[halo]).all()
    assert not np.isnan(r.data[(np.abs(X - 550100) > 12) | (np.abs(Y - 6237800) > 12)]).any()
    polder = (np.abs(X - 550150) < 1) & (np.abs(Y - 6237760) < 1)
    assert np.all(r.data[polder] == -4.0)  # vraie valeur négative conservée
    assert "dilatation de 5 px" in " ".join(r.provenance[0].notes)


def test_wfs_quality_failure_uses_cautious_5px_dilation(tmp_path):
    server = FakeGeoplateforme()
    server.lidar_present = False
    server.quality_status = 500
    server.rge_hole = lambda X, Y: (np.abs(X - 550100) < 2) & (np.abs(Y - 6237800) < 2)
    _, client, cache = make_env(tmp_path, server, max_retries=1)
    p = GeoplateformeElevationProvider(server.sources, client, cache)
    r = p.get_elevation(BBOX, 1.0, SurfaceKind.DTM)
    notes = " ".join(r.provenance[0].notes)
    assert "dilatation de 5 px" in notes and "prudente" in notes
    X, Y = r.cell_centers()
    assert np.isnan(r.data[(np.abs(X - 550100) < 6) & (np.abs(Y - 6237800) < 6)]).all()


def test_lidar_non_native_resolution_uses_coarse_rule(tmp_path):
    server = FakeGeoplateforme()
    server.lidar_hole = lambda X, Y: (X > 550150) & (Y > 6237850)
    _, _, _, p = provider(tmp_path, server)
    r = p.get_elevation(BBOX, 1.0, SurfaceKind.DTM)
    assert any("requête non native" in n for n in r.provenance[0].notes)
    assert r.provenance[0].fallback_used  # trous comblés par RGE ALTI


def test_cache_second_call_makes_zero_requests(tmp_path):
    server, client, cache, p = provider(tmp_path)
    r1 = p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    n1 = client.request_count
    assert n1 > 0 and cache.stats.hits == 0
    r2 = p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)
    assert client.request_count == n1  # 0 requête
    assert cache.stats.hits >= 2  # WFS + GetMap
    assert np.array_equal(r1.data, r2.data)


def test_service_exception_is_explicit(tmp_path):
    server = FakeGeoplateforme()
    server.xml_layers.add(server.sources.need("dtm_near").layer or "")
    _, _, _, p = provider(tmp_path, server)
    with pytest.raises(ServiceExceptionError, match="couche inconnue"):
        p.get_elevation(BBOX, 0.5, SurfaceKind.DTM)


def test_wrong_kind_raises(tmp_path):
    _, _, _, p = provider(tmp_path)
    with pytest.raises(ValueError):
        p.get_elevation(BBOX, 0.5, SurfaceKind.ORTHO)


# --------------------------------------------------------------------------- ortho
def ortho(tmp_path, server=None):  # type: ignore[no-untyped-def]
    server, client, cache = make_env(tmp_path, server)
    return server, GeoplateformeOrthoProvider(server.sources, client, cache)


def test_ortho_rgb_uint8_on_snapped_bbox(tmp_path):
    server, o = ortho(tmp_path)
    r = o.get_ortho(BBOX, 0.2)
    assert r.data.dtype == np.uint8 and r.data.shape == (1000, 1000, 3)
    assert r.bbox.xmin == pytest.approx(550000.0) and r.bbox.ymax == pytest.approx(6237900.0)
    assert not r.provenance[0].fallback_used
    assert server.count("wms-r") == 1


def test_ortho_blank_main_uses_express_fallback(tmp_path):
    server = FakeGeoplateforme()
    server.blank_layers.add(server.sources.need("ortho").layer or "")
    _, o = ortho(tmp_path, server)
    r = o.get_ortho(BBOX, 0.2)
    assert r.provenance[0].fallback_used and r.provenance[1].fallback_used
    assert r.provenance[1].layer == server.sources.need("ortho_fallback").layer
    assert (r.data.min(axis=2) < 250).mean() > 0.99  # image du repli, plus blanche


def test_ortho_both_blank_keeps_main_with_note(tmp_path):
    server = FakeGeoplateforme()
    for n in ("ortho", "ortho_fallback"):
        server.blank_layers.add(server.sources.need(n).layer or "")
    _, o = ortho(tmp_path, server)
    r = o.get_ortho(BBOX, 0.2)
    assert len(r.provenance) == 1 and "pas meilleur" in " ".join(r.provenance[0].notes)
    assert r.provenance[0].nodata_fraction > 0.99


# --------------------------------------------------------------------------- scène complète
def test_acquire_scene_progress_and_hosts(tmp_path):
    server, client, cache = make_env(tmp_path)
    steps: list[tuple[str, float]] = []

    @contextlib.contextmanager
    def opener(url):  # type: ignore[no-untyped-def]
        import rasterio

        with rasterio.open(ROOT / "data/samples/copernicus_glo30_200px.tif") as ds:
            yield ds

    res = acquire(
        BBOX,
        viewpoints_xy=[(550100.0, 6237800.0)],
        far_radius_m=500.0,
        mid_radius_m=150.0,
        progress=lambda s, f: steps.append((s, f)),
        far_resolution=25.0,
        sources=server.sources,
        client=client,
        cache=cache,
    )
    scene = res.scene
    assert scene.dtm.transform == scene.dsm.transform and scene.dtm.shape == scene.dsm.shape
    assert scene.ortho is not None and scene.far_dem is not None
    assert scene.far_dem.res == 25.0 and scene.far_dem.bbox.width >= 1000.0
    assert scene.frame.origin_x == pytest.approx(550100.0)
    assert not np.isnan(scene.dtm.data).any()
    fr = [f for _, f in steps]
    assert fr[0] == 0.0 and fr[-1] == 1.0 and fr == sorted(fr)
    assert {s for s, _ in steps} >= {
        "MNT",
        "MNS",
        "ortho",
        "relief intermédiaire",
        "relief lointain",
    }
    # cascade de rendu (*mid_dems, far_dem) : du plus fin au plus grossier
    assert len(scene.mid_dems) == 1 and scene.mid_dems[0].res == 5.0
    cascade = [scene.dtm.res, *(m.res for m in scene.mid_dems), scene.far_dem.res]
    assert cascade == sorted(cascade) and len(set(cascade)) == 3
    ring = BBOX.buffer(150.0).snap(5.0)
    mb = scene.mid_dems[0].bbox
    assert mb.xmin <= ring.xmin and mb.ymax >= ring.ymax and mb.xmax >= ring.xmax
    assert res.hosts_contacted == {"data.geopf.fr"} <= ALLOWED_HOSTS
    assert res.cache_misses > 0
    # 2e acquisition : aucune requête
    n = client.request_count
    res2 = acquire(
        BBOX,
        viewpoints_xy=[(550100.0, 6237800.0)],
        far_radius_m=500.0,
        mid_radius_m=150.0,
        far_resolution=25.0,
        sources=server.sources,
        client=client,
        cache=cache,
    )
    assert client.request_count == n and res2.cache_misses == 0 and res2.cache_hits > 0
    assert res2.hosts_contacted == set()  # delta de l'appel, pas cumulatif
    assert np.array_equal(res2.scene.dtm.data, scene.dtm.data)
    assert (
        acquire_scene(
            BBOX,
            far_radius_m=0,
            mid_radius_m=0,
            with_ortho=False,
            sources=server.sources,
            client=client,
            cache=cache,
        ).far_dem
        is None
    )


def test_acquire_fills_residual_holes_and_reports(tmp_path):
    server = FakeGeoplateforme()
    server.lidar_hole = lambda X, Y: (X > 550150) & (Y > 6237850)
    server.rge_hole = lambda X, Y: (X > 550180) & (Y > 6237880)  # trou aussi dans le repli
    server2, client, cache = make_env(tmp_path, server)
    res = acquire(
        BBOX,
        far_radius_m=0,
        mid_radius_m=0,
        with_ortho=False,
        sources=server.sources,
        client=client,
        cache=cache,
    )
    assert not np.isnan(res.scene.dtm.data).any() and not np.isnan(res.scene.dsm.data).any()
    assert any("plus proche voisin" in w for w in res.warnings)
    assert any("plus proche voisin" in n for n in res.scene.dtm.provenance[-1].notes)


# --------------------------------------------------------------------------- anneau intermédiaire
def mid_provider(tmp_path, server=None):  # type: ignore[no-untyped-def]
    return provider(tmp_path, server)


def test_mid_dem_dsm_keeps_isolated_tree_via_max_aggregation(tmp_path):
    """Un arbre isolé d'un pixel (1 m) survit à la réduction 1 m -> 5 m (maximum, pas moyenne)."""
    server = FakeGeoplateforme()
    server.dsm_spike = lambda X, Y: (np.abs(X - 550101) < 0.4) & (np.abs(Y - 6237802) < 0.4)
    server, client, cache, p = provider(tmp_path, server)
    ring = BBOX.buffer(100.0)
    r = p.get_mid_dem(ring, 5.0, "dsm")
    assert r.res == 5.0 and r.data.dtype == np.float32
    X, Y = r.cell_centers()
    cell = (np.abs(X - 550102.5) < 2.6) & (np.abs(Y - 6237802.5) < 2.6)
    cell &= (X - 2.5 <= 550101) & (X + 2.5 > 550101) & (Y - 2.5 <= 6237802) & (Y + 2.5 > 6237802)
    assert cell.sum() == 1
    assert r.data[cell][0] > base_z(X, Y)[cell][0] + 5.0 + 29.0  # +35 conservé (moyenne : +11)
    notes = " ".join(n for pv in r.provenance for n in pv.notes)
    assert "par maximum de blocs 5x5" in notes
    # requêtes de la grille fine 1 m (pas de WMS à 5 m pour le MNS)
    widths = {int(q["WIDTH"]) for req in server.requests if "WIDTH" in (q := dict(req.url.params))}
    assert 5 * r.shape[1] in widths


def test_mid_dem_without_lidar_is_rgealti_with_warning(tmp_path):
    from vueterrain.acquisition import acquire

    server = FakeGeoplateforme()
    server.lidar_present = False
    server, client, cache = make_env(tmp_path, server)
    res = acquire(
        BBOX,
        far_radius_m=0,
        with_ortho=False,
        mid_radius_m=150.0,
        sources=server.sources,
        client=client,
        cache=cache,
    )
    (mid,) = res.scene.mid_dems
    X, Y = mid.cell_centers()
    inner = (X > 549900) & (X < 550300) & (Y > 6237600) & (Y < 6238000)
    assert np.allclose(mid.data[inner], (base_z(X, Y) + 0.3)[inner], atol=1e-3)  # sol nu RGE
    assert any("anneau intermédiaire sans sursol" in w for w in res.warnings)
    assert any("sursol inconnu" in n for pv in mid.provenance for n in pv.notes)


def test_mid_dem_holes_filled_by_rgealti_ground_noted(tmp_path):
    server = FakeGeoplateforme()
    server.lidar_hole = lambda X, Y: (X > 550080) & (Y > 6237800)
    _, _, _, p = provider(tmp_path, server)
    r = p.get_mid_dem(BBOX.buffer(100.0), 5.0, "dsm")
    assert not np.isnan(r.data).any()
    notes = " ".join(n for pv in r.provenance for n in pv.notes)
    assert "sursol inconnu à ces endroits" in notes
    assert any(pv.fallback_used for pv in r.provenance)


def test_mid_params_disable_and_dtm_surface(tmp_path):
    from vueterrain.acquisition import acquire

    server, client, cache = make_env(tmp_path)
    kw = dict(far_radius_m=0, with_ortho=False, sources=server.sources, client=client, cache=cache)
    assert acquire(BBOX, mid_radius_m=0, **kw).scene.mid_dems == ()  # type: ignore[arg-type]
    r = acquire(BBOX, mid_radius_m=120.0, mid_resolution=10.0, mid_surface="dtm", **kw)  # type: ignore[arg-type]
    (m,) = r.scene.mid_dems
    assert m.res == 10.0
    X, Y = m.cell_centers()
    assert np.allclose(m.data, base_z(X, Y), atol=1.0)  # MNT (pas +5 m de sursol)
    with pytest.raises(ValueError):
        GeoplateformeElevationProvider(server.sources, client, cache).get_mid_dem(
            BBOX, 5.0, "autre"
        )


def test_default_far_resolution_adapts_to_radius(tmp_path):
    from vueterrain.acquisition import acquire

    server, client, cache = make_env(tmp_path)
    kw = dict(with_ortho=False, mid_radius_m=0, sources=server.sources, client=client, cache=cache)
    near = acquire(BBOX, far_radius_m=3000.0, **kw)  # type: ignore[arg-type]
    far = acquire(BBOX, far_radius_m=51_000.0, **kw)  # type: ignore[arg-type]
    assert near.scene.far_dem.res == 25.0 and far.scene.far_dem.res == 50.0  # type: ignore[union-attr]
