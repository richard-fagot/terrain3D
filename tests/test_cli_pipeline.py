"""Façade `pipeline` : limite de surface, conversions, cache de scène, aides cartographiques."""

from __future__ import annotations

import math
import zipfile
from pathlib import Path

import numpy as np
import pytest

from tests.terrain_fixtures import make_scene
from vueterrain import pipeline as pl
from vueterrain.acquisition import AcquisitionResult
from vueterrain.domain import Bbox, GeoTransform, Raster, Session

BBOX = Bbox(550000.0, 6237700.0, 550100.0, 6237800.0)


def test_surface_limit_default_and_message() -> None:
    assert pl.surface_limit_message(Bbox(0, 0, 500, 500)) is None
    msg = pl.surface_limit_message(Bbox(0, 0, 501, 200))
    assert msg is not None and "500" in msg
    for word in ("LiDAR", "maillage", "mémoire"):
        assert word in msg
    assert pl.surface_limit_message(Bbox(0, 0, 900, 900), 1000) is None
    with pytest.raises(pl.SurfaceLimitError):
        pl.check_surface(Bbox(0, 0, 600, 600))


def test_wgs84_l93_roundtrip_matches_test_point() -> None:
    x, y = pl.point_to_l93(1.156199, 43.223504, "EPSG:4326")
    assert (x, y) == pytest.approx((550114.3, 6237783.3), abs=0.5)
    lat, lon = pl.l93_to_wgs84(x, y)
    assert (lat, lon) == pytest.approx((43.223504, 1.156199), abs=1e-6)
    b = pl.bbox_to_l93(1.1550, 43.2230, 1.1570, 43.2240, "EPSG:4326")
    s, w, n, e = pl.bbox_to_wgs84(b)
    assert s <= 43.2230 and w <= 1.1550 and n >= 43.2240 and e >= 1.1570


def test_make_viewpoint_true_north_converts() -> None:
    v = pl.make_viewpoint("a", 550100.0, 6237800.0, 1.1, (150, 240))
    assert v.sectors[0].az_start == 150.0
    t = pl.make_viewpoint("a", 550100.0, 6237800.0, 1.1, (150, 240), true_north=True)
    assert t.sectors[0].az_start == pytest.approx(150 + 1.34, abs=0.05)  # vrai = L93 + γ, γ<0


def test_sector_polygon_points_to_azimuth() -> None:
    x, y = 550000.0, 6237700.0
    poly = pl.sector_polygon(x, y, 90.0, 90.0 + 1e-6, 1000.0, 2)
    (clat, clon), (lat, lon) = poly[0], poly[1]
    assert lon > clon and abs(lat - clat) < 0.001  # azimut 90° L93 : vers l'est
    full = pl.sector_polygon(x, y, 0.0, 360.0, 100.0, 16)
    assert len(full) == 16 + 0  # arc complet : pas de sommet central


def test_session_digest_ignores_output_dir_only() -> None:
    a = Session(bbox=BBOX)
    b = Session(bbox=BBOX, output_dir="ailleurs")
    assert pl.session_digest(a) == pl.session_digest(b)
    assert pl.session_digest(a, 1) != pl.session_digest(a, 2)
    c = Session(bbox=Bbox(550000.0, 6237700.0, 550100.0, 6237801.0))
    assert pl.session_digest(a) != pl.session_digest(c)


def test_generate_progress_steps_and_scene_cache(tmp_path: Path) -> None:
    calls: list[int] = []

    def fake(bbox, vps=(), far=0.0, progress=None, **kw):  # type: ignore[no-untyped-def]
        calls.append(1)
        if progress:
            for f in (0.0, 0.2, 0.5, 0.6, 0.8, 1.0):
                progress("x", f)
        return AcquisitionResult(make_scene(100.0), [], {}, set())

    seen: list[tuple[str, float]] = []
    s = Session(bbox=BBOX)
    gen = pl.generate_terrain(s, tmp_path, lambda n, f: seen.append((n, f)), acquire_fn=fake)
    fracs = [f for _, f in seen]
    assert fracs == sorted(fracs) and fracs[-1] == 1.0
    assert {n for n, _ in seen} == set(pl.GENERATE_STEPS)
    assert (tmp_path / "terrain.glb").is_file() and (tmp_path / "scene_cache.pkl").is_file()
    assert not gen.from_cache and len(calls) == 1
    # 2e génération : scène relue du disque
    gen2 = pl.generate_terrain(s, tmp_path, acquire_fn=fake)
    assert gen2.from_cache and len(calls) == 1
    # autre zone : cache invalide
    s2 = Session(bbox=Bbox(550000.0, 6237700.0, 550090.0, 6237790.0))
    assert pl.generate_terrain(s2, tmp_path / "b", acquire_fn=fake).from_cache is False


def test_corrupt_scene_cache_is_ignored(tmp_path: Path) -> None:
    (tmp_path / pl.SCENE_CACHE_NAME).write_bytes(b"pas un pickle")
    assert pl.load_scene_cache(tmp_path, "k") is None


def test_analyze_needs_viewpoint(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="point de vue"):
        pl.analyze(Session(bbox=BBOX), make_scene(100.0), tmp_path)


def test_generate_rejects_large_zone_before_network(tmp_path: Path) -> None:
    def boom(*a, **k):  # type: ignore[no-untyped-def]
        raise AssertionError("réseau appelé")

    with pytest.raises(pl.SurfaceLimitError):
        pl.generate_terrain(Session(bbox=Bbox(0, 0, 900, 900)), tmp_path, acquire_fn=boom)


def test_heatmap_overlay_wgs84_masks_nan_and_orients_north_up() -> None:
    n = 40
    data = np.tile(np.linspace(0, 100, n, dtype=np.float32), (n, 1))  # croît vers l'est
    data[:5, :] = np.nan  # bande nord exclue
    r = Raster(data, GeoTransform(550000.0, 6237800.0, 1.0))
    ov = pl.heatmap_overlay_wgs84(r, 64)
    h, w, _ = ov.rgba.shape
    assert ov.rgba[0, w // 2, 3] == 0  # nord = ligne 0, exclu : transparent
    assert ov.rgba[h - 1, w // 2, 3] == 255
    left, right = ov.rgba[h - 2, 2], ov.rgba[h - 2, w - 3]
    assert left[1] > left[0] and right[0] > right[1]  # vert à l'ouest (bas), rouge à l'est
    s, we, no, ea = ov.bounds
    assert s < no and we < ea and math.isclose(ov.vmin, 0.0, abs_tol=1.0)


def test_zip_files(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a")
    data = pl.zip_files(
        {"a.txt": tmp_path / "a.txt", "b.txt": tmp_path / "absent"}, ["a.txt", "b.txt"]
    )
    p = tmp_path / "z.zip"
    p.write_bytes(data)
    assert zipfile.ZipFile(p).namelist() == ["a.txt"]


def test_mesh_settings_auto_and_override() -> None:
    small, large = Bbox(0, 0, 200, 200), Bbox(0, 0, 500, 500)
    assert pl.mesh_settings(small, pl.PipelineOptions()) == (60.0, 0.5)
    assert pl.mesh_settings(large, pl.PipelineOptions()) == (40.0, 1.0)
    assert pl.mesh_settings(large, pl.PipelineOptions(max_error_m=0.5, near_radius_m=60.0)) == (
        60.0,
        0.5,
    )
    warm, cold = pl.estimate_duration_s(large)
    assert 20 < warm < cold


def test_generate_passes_mesh_settings_and_warns_under_canopy(tmp_path: Path) -> None:
    seen: dict[str, float] = {}

    def fake_export(scene, out, vps, objs, progress=None, **kw):  # type: ignore[no-untyped-def]
        seen.update(kw)
        meta = tmp_path / "metadata.json"
        meta.write_text('{"viewpoints": [{"id": "pv1", "dsm_minus_dtm_m": 6.0}]}')
        return {"terrain.glb": tmp_path / "terrain.glb", "metadata.json": meta}

    def fake(bbox, vps=(), far=0.0, progress=None, **kw):  # type: ignore[no-untyped-def]
        return AcquisitionResult(make_scene(100.0), [], {}, set())

    s = Session(bbox=BBOX, viewpoints=[pl.make_viewpoint("pv1", 550050.0, 6237750.0, 1.1)])
    gen = pl.generate_terrain(s, tmp_path, acquire_fn=fake, export_fn=fake_export)
    assert seen == {"near_radius": 60.0, "max_error": 0.5}
    assert any("canopée" in w for w in gen.warnings)
