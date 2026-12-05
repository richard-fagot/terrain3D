"""Ortho basse résolution de l'anneau intermédiaire (ADR 0012) : acquisition + cache de scène."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from tests.test_acquisition_fakes import FakeGeoplateforme, make_env
from tests.test_cli_pipeline import _full_scene
from vueterrain import pipeline as pl
from vueterrain.acquisition import acquire
from vueterrain.acquisition.http import AcquisitionError
from vueterrain.domain import Bbox, GeoTransform, Raster, Session

BBOX = Bbox(550000, 6237700, 550200, 6237900)
KW = dict(far_radius_m=0, mid_radius_m=300.0, mid_surface="dtm")


def _acq(tmp_path, server=None, **kw):  # type: ignore[no-untyped-def]
    server, client, cache = make_env(tmp_path, server)
    args = {**KW, **kw}
    return (
        server,
        client,
        cache,
        acquire(BBOX, sources=server.sources, client=client, cache=cache, **args),
    )


def test_mid_ortho_extent_resolution_and_cache(tmp_path: Path) -> None:
    server, client, cache, res = _acq(tmp_path)
    mo = res.scene.mid_ortho
    assert mo is not None and mo.data.dtype == np.uint8 and mo.data.shape[-1] == 3
    assert mo.res == 2.0
    ring = BBOX.buffer(300.0)
    assert mo.bbox.xmin <= ring.xmin and mo.bbox.ymax >= ring.ymax
    assert mo.bbox.xmax >= ring.xmax and mo.bbox.ymin <= ring.ymin
    assert res.scene.ortho is not None and res.scene.ortho.res != mo.res
    assert res.hosts_contacted == {"data.geopf.fr"}
    n = client.request_count
    res2 = acquire(BBOX, sources=server.sources, client=client, cache=cache, **KW)
    assert client.request_count == n  # tout vient du cache disque
    assert np.array_equal(res2.scene.mid_ortho.data, mo.data)  # type: ignore[union-attr]


def test_mid_ortho_resolution_parameter_and_cap(tmp_path: Path) -> None:
    _, _, _, res = _acq(tmp_path, mid_ortho_resolution=4.0)
    assert res.scene.mid_ortho is not None and res.scene.mid_ortho.res == 4.0
    # anneau de 6 km avec 1 m demandé : plafonné à 2500 px de côté (3 m)
    _, _, _, res = _acq(
        tmp_path / "b", mid_radius_m=3000.0, mid_resolution=50.0, mid_ortho_resolution=1.0
    )
    mo = res.scene.mid_ortho
    assert mo is not None and mo.res >= 3.0 and max(mo.shape[:2]) <= 2600


def test_mid_ortho_disabled_cases(tmp_path: Path) -> None:
    for kw in ({"with_mid_ortho": False}, {"with_ortho": False}, {"mid_radius_m": 0}):
        _, _, _, res = _acq(tmp_path / str(sorted(kw)), **kw)
        assert res.scene.mid_ortho is None, kw


def test_mid_ortho_failure_is_not_fatal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from vueterrain.acquisition import pipeline as ap

    orig = ap.GeoplateformeOrthoProvider.get_ortho

    def flaky(self, bbox, resolution=None, progress=None):  # type: ignore[no-untyped-def]
        if bbox.width > BBOX.width + 1:
            raise AcquisitionError("panne simulée")
        return orig(self, bbox, resolution, progress)

    monkeypatch.setattr(ap.GeoplateformeOrthoProvider, "get_ortho", flaky)
    _, _, _, res = _acq(tmp_path)
    assert res.scene.mid_ortho is None and res.scene.ortho is not None
    assert res.scene.mid_dems
    assert any("ortho de l'anneau" in w for w in res.warnings)


def test_mid_ortho_blank_layer_falls_back(tmp_path: Path) -> None:
    server = FakeGeoplateforme()
    ortho_layer = server.sources.need("ortho").layer
    assert ortho_layer
    server.blank_layers = {ortho_layer}
    _, _, _, res = _acq(tmp_path, server)
    mo = res.scene.mid_ortho
    assert mo is not None and any(p.fallback_used for p in mo.provenance)
    assert any("repli" in w for w in res.warnings)


def test_scene_cache_roundtrip_with_mid_ortho(tmp_path: Path) -> None:
    sc = _full_scene()
    rgb = (np.arange(4 * 5 * 3) % 256).astype(np.uint8).reshape(4, 5, 3)
    mo = Raster(rgb, GeoTransform(549000.0, 6239000.0, 2.0), sc.dtm.crs, sc.dtm.provenance)
    sc = replace(sc, mid_ortho=mo)
    pl.save_scene_cache(sc, tmp_path, "k")
    back = pl.load_scene_cache(tmp_path, "k")
    assert back is not None and back.mid_ortho is not None
    assert back.mid_ortho.data.dtype == np.uint8
    np.testing.assert_array_equal(back.mid_ortho.data, rgb)
    assert back.mid_ortho.transform == mo.transform
    assert back.mid_ortho.provenance == mo.provenance
    pl.save_scene_cache(replace(sc, mid_ortho=None), tmp_path, "k")
    back = pl.load_scene_cache(tmp_path, "k")
    assert back is not None and back.mid_ortho is None


def test_cache_version_bumped_for_mid_ortho(tmp_path: Path) -> None:
    assert pl.CACHE_VERSION >= 3


def test_scene_key_depends_on_mid_ortho_options() -> None:
    s = Session(bbox=BBOX)
    base = pl.scene_key(s, pl.PipelineOptions())
    assert pl.scene_key(s, pl.PipelineOptions(with_mid_ortho=False)) != base
    assert pl.scene_key(s, pl.PipelineOptions(mid_ortho_resolution_m=4.0)) != base


def test_view_params_do_not_change_generation_key() -> None:
    s = Session(bbox=BBOX)
    base = pl.session_digest(s, pl.PipelineOptions().for_generation())
    for opt in (
        pl.PipelineOptions(view_el_min_deg=-30.0),
        pl.PipelineOptions(view_el_max_deg=40.0),
        pl.PipelineOptions(view_margin_deg=10.0),
    ):
        assert pl.session_digest(s, opt.for_generation()) == base
        assert pl.session_digest(s, opt) != pl.session_digest(s, pl.PipelineOptions())
    # les autres options comptent toujours
    assert pl.session_digest(s, pl.PipelineOptions(relief="sursol").for_generation()) != base


def test_mid_ortho_provenance_in_report_and_metadata() -> None:
    """La provenance de l'ortho intermédiaire (et des DEM intermédiaires) est tracée."""
    from tests.terrain_fixtures import make_scene
    from vueterrain.analysis.attributions import scene_provenance
    from vueterrain.domain import Provenance
    from vueterrain.export.metadata import collect_provenance

    p_mo = Provenance("IGN WMS-R", "ORTHO-MID", "https://data.geopf.fr/wms-r", 2.0, "LO", "© IGN")
    p_md = Provenance("IGN WMS-R", "DEM-MID", "https://data.geopf.fr/wms-r", 5.0, "LO", "© IGN")
    sc = make_scene(100.0)
    mo = Raster(np.zeros((4, 4, 3), np.uint8), GeoTransform(0.0, 4.0, 1.0), provenance=(p_mo,))
    md = Raster(np.zeros((4, 4), np.float32), GeoTransform(0.0, 4.0, 1.0), provenance=(p_md,))
    sc = replace(sc, mid_ortho=mo, mid_dems=(md,))
    roles = dict((p.layer, role) for role, p in scene_provenance(sc))
    assert "ORTHO-MID" in roles and "intermédiaire" in roles["ORTHO-MID"].lower()
    layers = [p.layer for p in collect_provenance(sc)]
    assert "ORTHO-MID" in layers and "DEM-MID" in layers
