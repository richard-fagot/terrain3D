"""Tests hors réseau : sources, client HTTP, cache, grilles, règles nodata, décodage."""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import numpy as np
import pytest

from vueterrain import __version__
from vueterrain.acquisition import (
    ALLOWED_HOSTS,
    USER_AGENT,
    AcquisitionError,
    DiskCache,
    HostNotAllowedError,
    HttpClient,
    ServiceExceptionError,
    load_sources,
)
from vueterrain.acquisition.copernicus import tile_name, tiles_for_lonlat_bounds
from vueterrain.acquisition.grid import make_grid, reduce_max, subdivide
from vueterrain.acquisition.http import HttpStatusError
from vueterrain.acquisition.nodata import dilation_px, mask_coarse, mask_native
from vueterrain.acquisition.sources import NodataRule
from vueterrain.acquisition.wms import decode_bil, decode_geotiff
from vueterrain.domain import Bbox

ROOT = Path(__file__).resolve().parents[1]
TEST_BBOX = Bbox(550000, 6237700, 550200, 6237900)


def client_for(handler, **kw) -> HttpClient:  # type: ignore[no-untyped-def]
    kw.setdefault("sleep", lambda s: None)
    kw.setdefault("max_rps", 0)
    return HttpClient(transport=httpx.MockTransport(handler), **kw)


# --------------------------------------------------------------------------- sources
def test_sources_typed_loading():
    s = load_sources()
    dtm = s.need("dtm_near")
    assert dtm.layer and dtm.native_res == 0.5 and dtm.byte_order_code == "<"
    assert dtm.nodata_rule is not None and dtm.nodata_rule.value == -9999.0
    assert dtm.tile_px <= 2048 and dtm.crs_override == "EPSG:2154"
    assert s.need("far_dem").requested_resolution_m == 25.0
    assert s.need("dtm_fallback").nodata_rule.value == -99999.0  # type: ignore[union-attr]
    assert s.wfs_service("lidar_hd_index").typename.endswith(":metadata")
    assert s.test_zone_bbox == (550000.0, 6237700.0, 550200.0, 6237900.0)


def test_no_hardcoded_layer_or_host_outside_whitelist():
    """Aucun nom de couche en dur ; les hôtes n'apparaissent que dans http.py (liste blanche)."""
    layer_re = re.compile(r"IGNF_LIDAR|ELEVATIONGRIDCOVERAGE|ORTHOIMAGERY|PLANIGN")
    host_re = re.compile(r"https?://[a-z0-9.-]+\.[a-z]{2,}")
    for p in (ROOT / "src/vueterrain/acquisition").glob("*.py"):
        text = p.read_text(encoding="utf-8")
        assert not layer_re.search(text), f"nom de couche en dur dans {p.name}"
        if p.name != "http.py":
            hosts = [
                h
                for h in host_re.findall(text)
                if not h.startswith(("https://spacedata", "http://"))
            ]
            assert not hosts, f"URL en dur dans {p.name}: {hosts}"


# --------------------------------------------------------------------------- client http
def test_allowed_hosts_exact_list():
    assert {
        "data.geopf.fr",
        "copernicus-dem-30m.s3.amazonaws.com",
        "copernicus-dem-30m.s3.eu-central-1.amazonaws.com",
        "api.panoramax.xyz",
        "panoramax.ign.fr",
        "panoramax.openstreetmap.fr",
        "tile.openstreetmap.org",
    } == ALLOWED_HOSTS


def test_user_agent_and_hosts_journal():
    seen = {}

    def h(req: httpx.Request) -> httpx.Response:
        seen["ua"] = req.headers["user-agent"]
        return httpx.Response(200, content=b"ok")

    c = client_for(h)
    c.get("https://data.geopf.fr/x")
    assert seen["ua"] == USER_AGENT == f"vueterrain/{__version__} (+open data)"
    assert c.hosts_contacted() == {"data.geopf.fr"} and c.request_count == 1


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/x",
        "http://evil.data.geopf.fr.example.org/x",
        "https://api.openstreetmap.org/x",
        "ftp://data.geopf.fr/x",
    ],
)
def test_unauthorized_host_refused_before_sending(url: str):
    called = []
    c = client_for(lambda req: called.append(req) or httpx.Response(200))
    with pytest.raises(HostNotAllowedError):
        c.get(url)
    assert not called and c.request_count == 0 and c.hosts_contacted() == set()


def test_redirect_to_unauthorized_host_refused():
    def h(req: httpx.Request) -> httpx.Response:
        if req.url.host == "data.geopf.fr":
            return httpx.Response(302, headers={"location": "https://evil.example.com/y"})
        raise AssertionError("ne doit pas être atteint")

    c = client_for(h)
    with pytest.raises(HostNotAllowedError):
        c.get("https://data.geopf.fr/x")
    assert c.hosts_contacted() == {"data.geopf.fr"}


def test_redirect_within_whitelist_followed():
    def h(req: httpx.Request) -> httpx.Response:
        if req.url.host == "panoramax.ign.fr":
            return httpx.Response(302, headers={"location": "https://panoramax.openstreetmap.fr/a"})
        return httpx.Response(200, content=b"img")

    c = client_for(h)
    assert c.get("https://panoramax.ign.fr/a").content == b"img"
    assert c.hosts_contacted() == {"panoramax.ign.fr", "panoramax.openstreetmap.fr"}


def test_retry_backoff_on_5xx_and_429():
    sleeps: list[float] = []
    codes = iter([503, 429, 500, 200])
    calls = []

    def h(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        code = next(codes)
        return httpx.Response(code, content=b"ok" if code == 200 else b"")

    c = client_for(h, sleep=sleeps.append, backoff_s=0.5, max_retries=4)
    assert c.get("https://data.geopf.fr/x").content == b"ok"
    assert len(calls) == 4
    assert [s for s in sleeps if s > 0] == [0.5, 1.0, 2.0]  # backoff exponentiel


def test_retry_on_network_error_then_give_up():
    def h(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    c = client_for(h, max_retries=2)
    with pytest.raises(AcquisitionError, match="3 tentatives"):
        c.get("https://data.geopf.fr/x")
    assert c.request_count == 3


def test_4xx_not_retried_and_ok_statuses():
    c = client_for(lambda req: httpx.Response(404, text="absent"))
    with pytest.raises(HttpStatusError):
        c.get("https://data.geopf.fr/x")
    assert c.request_count == 1
    assert c.get("https://data.geopf.fr/x", ok_statuses=(404,)).status_code == 404


@pytest.mark.parametrize(
    "ctype", ["text/xml", "application/vnd.ogc.se_xml", "text/xml; charset=UTF-8"]
)
def test_ogc_service_exception_detected(ctype: str):
    body = (
        '<?xml version="1.0"?><ServiceExceptionReport>'
        '<ServiceException code="InvalidParameterValue">'
        "WIDTH query parameter exceed the limit (5010)</ServiceException></ServiceExceptionReport>"
    )
    c = client_for(lambda req: httpx.Response(200, headers={"content-type": ctype}, text=body))
    with pytest.raises(ServiceExceptionError, match="exceed the limit"):
        c.get("https://data.geopf.fr/wms-r/wms")
    # désactivable pour les services qui renvoient légitimement du XML
    assert c.get("https://data.geopf.fr/wfs", ogc_check=False).status_code == 200


def test_rate_limit_spaces_requests():
    t = {"now": 0.0}
    sleeps: list[float] = []

    def sleep(s: float) -> None:
        sleeps.append(s)
        t["now"] += s

    c = client_for(
        lambda req: httpx.Response(200), max_rps=4.0, sleep=sleep, clock=lambda: t["now"]
    )
    for _ in range(5):
        c.get("https://data.geopf.fr/x")
    assert sum(sleeps) == pytest.approx(4 * 0.25)  # 5 requêtes >= 1 s au total, <= 4 req/s


# --------------------------------------------------------------------------- cache
def test_cache_key_and_atomic_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    k = DiskCache.make_key("svc", "layer", (1, 2, 3, 4), 0.5, "bil")
    assert k == DiskCache.make_key("svc", "layer", (1.0, 2.0, 3.0, 4.0), 0.5, "bil")
    assert len(k) == 64
    for other in (
        DiskCache.make_key("svc", "layer2", (1, 2, 3, 4), 0.5, "bil"),
        DiskCache.make_key("svc", "layer", (1, 2, 3, 5), 0.5, "bil"),
        DiskCache.make_key("svc", "layer", (1, 2, 3, 4), 1.0, "bil"),
        DiskCache.make_key("svc", "layer", (1, 2, 3, 4), 0.5, "tif"),
        DiskCache.make_key("svc2", "layer", (1, 2, 3, 4), 0.5, "bil"),
    ):
        assert other != k
    c = DiskCache(tmp_path)
    assert c.get(k) is None
    c.put(k, b"abc")
    assert c.get(k) == b"abc"
    assert (c.stats.hits, c.stats.misses, c.stats.writes) == (1, 1, 1)
    assert not list(tmp_path.rglob(".tmp-*"))
    calls = []
    assert c.get_or_fetch("z" * 64, lambda: calls.append(1) or b"x") == b"x"
    assert c.get_or_fetch("z" * 64, lambda: calls.append(1) or b"y") == b"x"
    assert len(calls) == 1
    monkeypatch.setenv("VUETERRAIN_CACHE", str(tmp_path / "env"))
    assert DiskCache().root == tmp_path / "env"
    assert c.size_bytes() >= 4


# --------------------------------------------------------------------------- grille
def test_grid_native_alignment_matches_samples_and_sources_formula():
    g = make_grid(TEST_BBOX, 0.5)
    xmin, ymin, xmax, ymax = g.bounds
    # formule de sources.json : minx = round(x/res)*res - res/2 ; maxy = round(y/res)*res + res/2
    assert xmin == round(550000 / 0.5) * 0.5 - 0.25
    assert ymax == round(6237900 / 0.5) * 0.5 + 0.25
    # contient bbox.snap(res) et la fenêtre des échantillons (549999.75, 6237700.25, ...)
    snap = TEST_BBOX.snap(0.5)
    assert xmin <= snap.xmin and ymin <= snap.ymin and xmax >= snap.xmax and ymax >= snap.ymax
    assert xmin <= 549999.75 and ymax >= 6237900.25 and ymin <= 6237700.25
    assert g.shape == (401, 401)
    assert g.transform.res == 0.5 and g.transform.x0 == xmin and g.transform.y0 == ymax
    # centres de pixel sur les multiples de res
    assert ((xmin + 0.25) / 0.5) == round((xmin + 0.25) / 0.5)


def test_grid_ortho_offset0_is_bbox_snap():
    g = make_grid(Bbox(550000.1, 6237700.3, 550199.9, 6237899.7), 0.2, offset=0.0)
    s = Bbox(550000.1, 6237700.3, 550199.9, 6237899.7).snap(0.2)
    assert g.bounds == pytest.approx((s.xmin, s.ymin, s.xmax, s.ymax), abs=1e-6)


@pytest.mark.parametrize("res,offset,tile", [(0.5, 0.5, 64), (1.0, 0.5, 37), (0.2, 0.0, 100)])
def test_tiles_partition_grid_exactly(res: float, offset: float, tile: int):
    g = make_grid(Bbox(550000, 6237700, 550200, 6237900), res, offset)
    cover = np.zeros(g.shape, int)
    for t in g.tiles(tile):
        assert t.rows <= tile and t.cols <= tile
        cover[t.row0 : t.row0 + t.rows, t.col0 : t.col0 + t.cols] += 1
        # bbox de tuile cohérente avec la grille globale
        assert t.bbox[0] == pytest.approx(g.x0 + t.col0 * res, abs=1e-6)
        assert t.bbox[3] == pytest.approx(g.y0 - t.row0 * res, abs=1e-6)
        assert (t.bbox[2] - t.bbox[0]) == pytest.approx(t.cols * res, abs=1e-6)
    assert (cover == 1).all()


# --------------------------------------------------------------------------- nodata
RULE_LIDAR = NodataRule(value=-9999.0, mask_below=-1000.0, valid_min_m=-10.0, dilate_px=1)


def test_native_rule_exact_equality_keeps_real_deep_values():
    a = np.full((6, 6), 250.0, np.float32)
    a[2, 2] = -12.0  # vrai fond de carrière
    a[0, 0] = -9999.0
    a[5, 5] = -9999.0
    out = mask_native(a, RULE_LIDAR)
    assert out[2, 2] == -12.0
    assert np.isnan(out[0, 0]) and np.isnan(out[5, 5])
    assert np.isnan(out).sum() == 2  # aucune dilatation, aucun seuil -10 m


def test_coarse_rule_masks_interpolated_and_dilates():
    a = np.full((20, 20), 100.0, np.float32)
    a[8:12, 8:12] = -99999.0
    a[7, 7:13] = -60000.0  # anneau interpolé
    a[12, 7:13] = -300.0
    a[8:12, 12] = -5.0  # « mixte » entre -10 et 0
    out = mask_coarse(a, NodataRule(-99999.0), dilate_px=1)
    assert np.isnan(out[7:13, 7:13]).all()
    assert np.isnan(out[8:12, 12]).all()
    assert out[0, 0] == 100.0
    # dilatation de 3 px : le bord s'élargit
    out3 = mask_coarse(a, NodataRule(-99999.0), dilate_px=3)
    assert np.isnan(out3[5, 5]) and out3[0, 0] == 100.0


def test_dilation_px_formula():
    assert dilation_px(5.0, 1.0) == 5
    assert dilation_px(1.0, 0.5) == 2
    assert dilation_px(25.0, 25.0) == 1
    assert dilation_px(5.0, 25.0) == 1  # minimum 1
    assert dilation_px(None, 1.0) == 5  # valeur prudente


# --------------------------------------------------------------------------- décodage
def test_decode_bil_samples_and_errors():
    raw = (ROOT / "data/samples/dtm_lidar_0m5.bil").read_bytes()
    a = decode_bil(raw, 400, 400)
    assert a.dtype == np.float32 and a.shape == (400, 400)
    assert 302 < a.min() < 303 and 313 < a.max() < 314
    with pytest.raises(AcquisitionError):
        decode_bil(raw[:-4], 400, 400)
    with pytest.raises(AcquisitionError):  # mauvais ordre des octets -> valeurs aberrantes
        decode_bil(raw, 400, 400, ">")


def test_decode_geotiff_equals_bil_on_samples():
    bil = decode_bil((ROOT / "data/samples/dtm_lidar_0m5.bil").read_bytes(), 400, 400)
    tif = decode_geotiff((ROOT / "data/samples/dtm_lidar_0m5.tif").read_bytes(), 400, 400)
    assert np.array_equal(bil, tif)
    with pytest.raises(AcquisitionError):
        decode_geotiff((ROOT / "data/samples/dtm_lidar_0m5.tif").read_bytes(), 399, 400)


def test_copernicus_tile_naming_signed_floor():
    assert tile_name(-2, 43) == "Copernicus_DSM_COG_10_N43_00_W002_00_DEM"  # lon -1.5 -> floor -2
    assert tile_name(1, 43) == "Copernicus_DSM_COG_10_N43_00_E001_00_DEM"
    assert tile_name(-1, -1) == "Copernicus_DSM_COG_10_S01_00_W001_00_DEM"
    assert tile_name(5, 0) == "Copernicus_DSM_COG_10_N00_00_E005_00_DEM"
    assert tiles_for_lonlat_bounds(-1.5, 43.3, 1.2, 43.4) == [(-2, 43), (-1, 43), (0, 43), (1, 43)]
    assert tiles_for_lonlat_bounds(-0.2, -0.3, 0.2, 0.3) == [(-1, -1), (0, -1), (-1, 0), (0, 0)]


@pytest.mark.parametrize("res,f", [(5.0, 5), (10.0, 10), (2.0, 2), (5.0, 1)])
def test_subdivide_blocks_cover_coarse_pixels_exactly(res: float, f: int):
    g = make_grid(Bbox(550000, 6237700, 550123, 6237871), res)
    fine = subdivide(g, f)
    assert fine.res == pytest.approx(res / f) and fine.shape == (g.rows * f, g.cols * f)
    assert fine.bounds == pytest.approx(g.bounds, abs=1e-6)


def test_reduce_max_keeps_peak_and_ignores_nan():
    a = np.full((10, 10), 1.0, np.float32)
    a[1, 3] = 9.0
    a[5:, 5:] = np.nan
    a[6, 6] = 4.0
    out = reduce_max(a, 5)
    assert out.shape == (2, 2) and out[0, 0] == 9.0 and out[1, 1] == 4.0 and out[0, 1] == 1.0
    assert np.isnan(reduce_max(np.full((5, 5), np.nan, np.float32), 5)).all()
