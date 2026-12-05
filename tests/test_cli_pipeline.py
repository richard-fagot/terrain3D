"""Façade `pipeline` : limite de surface, conversions, cache de scène, aides cartographiques."""

from __future__ import annotations

import io
import json
import math
import pickle
import zipfile
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from tests.terrain_fixtures import make_scene
from vueterrain import pipeline as pl
from vueterrain.acquisition import AcquisitionResult
from vueterrain.domain import (
    Bbox,
    CandidatePosition,
    GeoTransform,
    Raster,
    Session,
    TerrainScene,
)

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
    # vrai secteur 150 -> 240 (sens horaire depuis le nord) : du SSE au SO
    sec = pl.sector_polygon(x, y, 150.0, 240.0, 1000.0, 7)
    (clat, clon), *arc = sec
    assert len(arc) == 7
    brg = [  # azimut (° depuis le nord) du centre vers chaque sommet
        math.degrees(math.atan2((lon - clon) * math.cos(math.radians(clat)), lat - clat)) % 360
        for lat, lon in arc
    ]
    assert brg[0] == pytest.approx(150.0, abs=1.5)
    assert brg[-1] == pytest.approx(240.0, abs=1.5)
    assert brg == sorted(brg)  # croissant : sens horaire
    assert arc[0][0] < clat and arc[-1][0] < clat  # les deux bords vers le sud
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
    assert (tmp_path / "terrain.glb").is_file() and (tmp_path / "scene_cache.npz").is_file()
    assert not gen.from_cache and len(calls) == 1
    # 2e génération : scène relue du disque
    gen2 = pl.generate_terrain(s, tmp_path, acquire_fn=fake)
    assert gen2.from_cache and len(calls) == 1
    # autre zone : cache invalide
    s2 = Session(bbox=Bbox(550000.0, 6237700.0, 550090.0, 6237790.0))
    assert pl.generate_terrain(s2, tmp_path / "b", acquire_fn=fake).from_cache is False


def test_corrupt_scene_cache_is_ignored(tmp_path: Path) -> None:
    (tmp_path / pl.SCENE_CACHE_NAME).write_bytes(b"pas un npz")
    assert pl.load_scene_cache(tmp_path, "k") is None


def _full_scene() -> TerrainScene:
    s = make_scene(60.0)
    far = Raster(
        np.arange(12, dtype=np.float32).reshape(3, 4) * np.float32(1.5),
        GeoTransform(549000.0, 6239000.0, 500.0),
        s.dtm.crs,
        s.dtm.provenance,
    )
    far.data[0, 0] = np.nan
    mid = Raster(
        np.ones((5, 5), np.float32) * 321.25, GeoTransform(549500.0, 6238500.0, 5.0), s.dtm.crs
    )
    return replace(s, far_dem=far, mid_dems=(mid,), warnings=("repli A", "trou B"))


def test_scene_cache_roundtrip_exact(tmp_path: Path) -> None:
    sc = _full_scene()
    p = pl.save_scene_cache(sc, tmp_path, "cle")
    assert p.name == "scene_cache.npz"
    assert pl.load_scene_cache(tmp_path, "autre") is None
    back = pl.load_scene_cache(tmp_path, "cle")
    assert back is not None
    assert back.bbox == sc.bbox and back.frame == sc.frame and back.warnings == sc.warnings
    for a, b in (
        (back.dtm, sc.dtm),
        (back.dsm, sc.dsm),
        (back.far_dem, sc.far_dem),
        (back.ortho, sc.ortho),
        (back.mid_dems[0], sc.mid_dems[0]),
    ):
        assert a is not None and b is not None
        assert a.data.dtype == b.data.dtype
        np.testing.assert_array_equal(a.data, b.data)
        assert a.transform == b.transform and a.crs == b.crs and a.provenance == b.provenance
    assert len(back.mid_dems) == 1


def test_scene_cache_never_unpickles(tmp_path: Path) -> None:
    marker = tmp_path / "pwned"

    class Evil:
        def __reduce__(self):  # type: ignore[no-untyped-def]
            return (marker.write_text, ("x",))

    blob = pickle.dumps(Evil())
    (tmp_path / "scene_cache.pkl").write_bytes(blob)
    (tmp_path / pl.SCENE_CACHE_NAME).write_bytes(blob)
    # npz dont un tableau est un objet picklé : refusé (allow_pickle=False)
    np.savez(tmp_path / "x.npz", meta=np.array([Evil()], dtype=object))
    (tmp_path / pl.SCENE_CACHE_NAME).write_bytes((tmp_path / "x.npz").read_bytes())
    assert pl.load_scene_cache(tmp_path, "k") is None
    assert not marker.exists()
    assert not hasattr(pl, "pickle")  # le module n'importe plus pickle


def test_scene_key_depends_on_scene_options() -> None:
    s = Session(bbox=BBOX)
    base = pl.scene_key(s, pl.PipelineOptions())
    for opt in (
        pl.PipelineOptions(mid_radius_m=0.0),
        pl.PipelineOptions(mid_radius_m=1000.0),
        pl.PipelineOptions(mid_resolution_m=10.0),
        pl.PipelineOptions(mid_surface="dsm"),
        pl.PipelineOptions(relief="sursol"),
        pl.PipelineOptions(far_radius_m=5000.0),
        pl.PipelineOptions(far_resolution_m=100.0),
        pl.PipelineOptions(resolution_m=1.0),
        pl.PipelineOptions(ortho_resolution_m=0.5),
        pl.PipelineOptions(with_ortho=False),
    ):
        assert pl.scene_key(s, opt) != base, opt
    # les options de maillage ne changent pas la scène
    assert pl.scene_key(s, pl.PipelineOptions(max_error_m=2.0, near_radius_m=10.0)) == base
    # relief « sol » (défaut) = anneau intermédiaire en MNT : même scène que mid_surface="dtm"
    assert pl.scene_key(s, pl.PipelineOptions(mid_surface="dtm")) == base
    # les paramètres de vue ne changent pas la scène
    assert pl.scene_key(s, pl.PipelineOptions(view_el_max_deg=40.0)) == base


def test_mid_radius_change_invalidates_scene_cache(tmp_path: Path) -> None:
    calls: list[dict] = []  # type: ignore[type-arg]

    def fake(bbox, vps=(), far=0.0, progress=None, **kw):  # type: ignore[no-untyped-def]
        calls.append(kw)
        return AcquisitionResult(make_scene(100.0), [], {}, set())

    s = Session(bbox=BBOX)
    pl.generate_terrain(s, tmp_path, acquire_fn=fake)
    pl.generate_terrain(s, tmp_path, acquire_fn=fake, options=pl.PipelineOptions(mid_radius_m=0.0))
    assert len(calls) == 2 and calls[1]["mid_radius_m"] == 0.0


def test_surface_checked_before_creating_output_dir(tmp_path: Path) -> None:
    out = tmp_path / "jamais"
    big = Session(bbox=Bbox(550000.0, 6237700.0, 551000.0, 6238700.0))
    with pytest.raises(pl.SurfaceLimitError):
        pl.generate_terrain(big, out)
    assert not out.exists()


def test_heatmap_unknown_object_message() -> None:
    s = Session(bbox=BBOX, viewpoints=[pl.make_viewpoint("pv1", 550050.0, 6237750.0, 1.1)])
    with pytest.raises(ValueError, match="Aucun objet d'identifiant « X »"):
        pl.analyze(s, make_scene(100.0), heatmap_for="X")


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


def test_zip_output_dir_excludes_cache_and_uploads(tmp_path: Path) -> None:
    (tmp_path / "metadata.json").write_text("{}")
    (tmp_path / "scene_cache.npz").write_bytes(b"x")
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads" / "a.glb").write_bytes(b"x")
    (tmp_path / "sous").mkdir()
    (tmp_path / "sous" / "b.png").write_bytes(b"x")
    names = zipfile.ZipFile(io.BytesIO(pl.zip_output_dir(tmp_path))).namelist()
    assert sorted(names) == ["metadata.json", "sous/b.png"]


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
    warm, cold = pl.estimate_duration_s(small)  # mesuré : 3 s à chaud, 66 s à froid
    assert 2 <= warm <= 6 and 55 <= cold <= 80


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
    # relief « sol » (défaut) : l'avertissement de canopée n'a pas de sens
    assert not any("canopée" in w for w in gen.warnings)
    assert json.loads((tmp_path / "metadata.json").read_text())["relief"] == "sol"
    sursol = pl.PipelineOptions(relief="sursol", use_scene_cache=False)
    gen = pl.generate_terrain(s, tmp_path, acquire_fn=fake, export_fn=fake_export, options=sursol)
    assert any("canopée" in w for w in gen.warnings)
    assert json.loads((tmp_path / "metadata.json").read_text())["relief"] == "sursol"


def test_generate_without_viewpoint_passes_bbox_center_as_full_resolution(tmp_path: Path) -> None:
    seen: dict[str, object] = {}

    def fake_export(scene, out, vps, objs, progress=None, **kw):  # type: ignore[no-untyped-def]
        seen.update(kw)
        return {"terrain.glb": tmp_path / "terrain.glb"}

    def fake(bbox, vps=(), far=0.0, progress=None, **kw):  # type: ignore[no-untyped-def]
        return AcquisitionResult(make_scene(100.0), [], {}, set())

    pl.generate_terrain(Session(bbox=BBOX), tmp_path, acquire_fn=fake, export_fn=fake_export)
    assert seen["full_resolution_xy"] == [
        ((BBOX.xmin + BBOX.xmax) / 2, (BBOX.ymin + BBOX.ymax) / 2)
    ]


def test_zip_output_dir_only_listed_files(tmp_path: Path) -> None:
    (tmp_path / "new.png").write_bytes(b"x")
    (tmp_path / "old.png").write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "new2.csv").write_bytes(b"x")
    only = [tmp_path / "new.png", tmp_path / "sub" / "new2.csv", tmp_path / "absent.txt"]
    names = zipfile.ZipFile(io.BytesIO(pl.zip_output_dir(tmp_path, only=only))).namelist()
    assert sorted(names) == ["new.png", "sub/new2.csv"]


def test_produced_paths_collects_generation_and_analysis(tmp_path: Path) -> None:
    from types import SimpleNamespace

    gen = SimpleNamespace(files={"a": tmp_path / "a"}, out_dir=tmp_path)
    ana = SimpleNamespace(files={"b": tmp_path / "b"}, report=tmp_path / "r.html", out_dir=tmp_path)
    got = pl.produced_paths(gen, ana)  # type: ignore[arg-type]
    assert tmp_path / "a" in got and tmp_path / "b" in got and tmp_path / "r.html" in got
    assert tmp_path / "session.json" in got
    assert pl.produced_paths(None, None) == set()


def _cand(x: float, y: float, score: float, in_sector: bool | None) -> CandidatePosition:
    return CandidatePosition(x, y, score, validated_score=score, in_sector=in_sector)


def test_heatmap_recommendation_prefers_in_sector_with_extra() -> None:
    best = [_cand(1, 1, 5.0, False), _cand(2, 2, 6.0, False), _cand(3, 3, 20.0, True)]
    rec = pl.heatmap_recommendation(best)
    assert rec.sector is best[2] and rec.overall is best[0]
    assert rec.overall_out_of_sector
    text = pl.heatmap_summary(best, 30.0)
    assert "dans le secteur d'intérêt" in text and "hors secteur" in text
    assert "20.0" in text and "5.0" in text and "30.0" in text
    marks = pl.heatmap_markers(best)
    assert [(m.rank, m.is_sector_best) for m in marks] == [(1, False), (2, False), (3, True)]
    assert [m.label for m in marks][2].startswith("Meilleure dans le secteur")
    assert "hors secteur" in marks[0].label


def test_heatmap_recommendation_no_duplicates_when_best_is_in_sector() -> None:
    best = [_cand(1, 1, 5.0, True), _cand(2, 2, 6.0, True)]
    rec = pl.heatmap_recommendation(best)
    assert rec.sector is best[0] and rec.overall is best[0] and not rec.overall_out_of_sector
    assert "hors secteur" not in pl.heatmap_summary(best, 30.0)
    marks = pl.heatmap_markers(best)
    assert [(m.rank, m.is_sector_best) for m in marks] == [(1, True), (2, False)]
    xy = [(m.candidate.x, m.candidate.y) for m in marks]
    assert len(xy) == len(set(xy))


def test_heatmap_recommendation_none_in_sector() -> None:
    best = [_cand(1, 1, 5.0, False)]
    rec = pl.heatmap_recommendation(best)
    assert rec.sector is None and rec.overall_out_of_sector
    assert "aucune" in pl.heatmap_summary(best, 30.0).lower()


def test_relief_drives_mid_surface_and_analysis_kwargs(tmp_path: Path) -> None:
    calls: list[dict] = []  # type: ignore[type-arg]
    seen: dict[str, object] = {}

    def fake(bbox, vps=(), far=0.0, progress=None, **kw):  # type: ignore[no-untyped-def]
        calls.append(kw)
        return AcquisitionResult(make_scene(100.0), [], {}, set())

    def fake_analysis(*a, **kw):  # type: ignore[no-untyped-def]
        seen.update(kw)
        return "ok"

    s = Session(bbox=BBOX, viewpoints=[pl.make_viewpoint("pv1", 550050.0, 6237750.0, 1.1)])
    opt = pl.PipelineOptions(use_scene_cache=False)
    pl.analyze(s, None, tmp_path, options=opt, acquire_fn=fake, analysis_fn=fake_analysis)
    assert calls[-1]["mid_surface"] == "dtm"  # relief « sol » par défaut
    assert seen["relief"] == "sol"
    assert (seen["view_el_min_deg"], seen["view_el_max_deg"]) == (-20.0, 25.0)
    assert seen["view_margin_deg"] == 5.0
    opt = pl.PipelineOptions(
        use_scene_cache=False, relief="sursol", view_el_min_deg=-10.0, view_el_max_deg=30.0
    )
    pl.analyze(s, None, tmp_path, options=opt, acquire_fn=fake, analysis_fn=fake_analysis)
    assert "mid_surface" not in calls[-1]  # défaut d'acquire() (MNS)
    assert seen["relief"] == "sursol" and seen["view_el_max_deg"] == 30.0
    # un argument explicite l'emporte sur les options
    pl.analyze(s, make_scene(100.0), tmp_path, options=opt, analysis_fn=fake_analysis, relief="sol")
    assert seen["relief"] == "sol"


def test_pipeline_options_validate_relief_and_view() -> None:
    with pytest.raises(ValueError):
        pl.PipelineOptions(relief="mns")
    with pytest.raises(ValueError):
        pl.PipelineOptions(view_el_min_deg=1.0)
    assert pl.PipelineOptions(relief="SURSOL").relief == "sursol"


def test_analyze_updates_metadata_relief(tmp_path: Path) -> None:
    """metadata.json reflète le relief de la DERNIÈRE analyse ; celui de la génération est
    conservé à part (`relief_generation`)."""

    def fake_export(scene, out, vps, objs, progress=None, **kw):  # type: ignore[no-untyped-def]
        meta = tmp_path / "metadata.json"
        meta.write_text('{"viewpoints": []}')
        return {"metadata.json": meta}

    def fake(bbox, vps=(), far=0.0, progress=None, **kw):  # type: ignore[no-untyped-def]
        return AcquisitionResult(make_scene(100.0), [], {}, set())

    s = Session(bbox=BBOX, viewpoints=[pl.make_viewpoint("pv1", 550050.0, 6237750.0, 1.1)])
    opt = pl.PipelineOptions(use_scene_cache=False)
    pl.generate_terrain(s, tmp_path, acquire_fn=fake, export_fn=fake_export, options=opt)
    meta = json.loads((tmp_path / "metadata.json").read_text())
    assert meta["relief"] == "sol" and meta["relief_generation"] == "sol"
    pl.analyze(
        s,
        make_scene(100.0),
        tmp_path,
        options=opt,
        analysis_fn=lambda *a, **k: "ok",
        relief="sursol",
    )
    meta = json.loads((tmp_path / "metadata.json").read_text())
    assert meta["relief"] == "sursol" and "MNS" in meta["relief_note"]
    assert meta["relief_generation"] == "sol"
    sursol = pl.PipelineOptions(use_scene_cache=False, relief="sursol")
    pl.analyze(s, make_scene(100.0), tmp_path, options=sursol, analysis_fn=lambda *a, **k: "ok")
    assert json.loads((tmp_path / "metadata.json").read_text())["relief"] == "sursol"
    pl.analyze(
        s,
        make_scene(100.0),
        tmp_path,
        options=sursol,
        analysis_fn=lambda *a, **k: "ok",
        relief="sol",
    )
    assert json.loads((tmp_path / "metadata.json").read_text())["relief"] == "sol"


def test_analyze_updates_metadata_provenance(tmp_path: Path) -> None:
    """`analyze --relief X` réacquérant la scène : metadata.json porte la provenance de la
    scène effectivement analysée (celle de la génération conservée à part)."""
    from vueterrain.domain import Provenance

    gen_prov = Provenance("Gen", "COUCHE.GEN", "https://data.geopf.fr/wms-r", 0.5, "LO", "© IGN")
    ana_prov = Provenance("Ana", "COUCHE.ANA", "https://data.geopf.fr/wms-r", 1.0, "LO", "© IGN")

    def with_prov(p: Provenance) -> TerrainScene:
        sc = make_scene(100.0)
        return replace(
            sc,
            dtm=replace(sc.dtm, provenance=(p,)),
            dsm=replace(sc.dsm, provenance=(p,)),
            ortho=None,
        )

    def fake_export(scene, out, vps, objs, progress=None, **kw):  # type: ignore[no-untyped-def]
        meta = tmp_path / "metadata.json"
        prov = [{"source": "Gen", "layer": "COUCHE.GEN"}]
        meta.write_text(json.dumps({"viewpoints": [], "provenance": prov}))
        return {"metadata.json": meta}

    s = Session(bbox=BBOX, viewpoints=[pl.make_viewpoint("pv1", 550050.0, 6237750.0, 1.1)])
    opt = pl.PipelineOptions(use_scene_cache=False)
    gen = lambda *a, **k: AcquisitionResult(with_prov(gen_prov), [], {}, set())  # noqa: E731
    pl.generate_terrain(s, tmp_path, acquire_fn=gen, export_fn=fake_export, options=opt)
    ana = lambda *a, **k: AcquisitionResult(with_prov(ana_prov), [], {}, set())  # noqa: E731
    pl.analyze(
        s,
        None,
        tmp_path,
        options=opt,
        acquire_fn=ana,
        analysis_fn=lambda *a, **k: "ok",
        relief="sursol",
    )
    meta = json.loads((tmp_path / "metadata.json").read_text())
    assert {p["layer"] for p in meta["provenance"]} == {"COUCHE.ANA"}
    assert {p["layer"] for p in meta["provenance_generation"]} == {"COUCHE.GEN"}
    assert "© IGN – Licence Ouverte Etalab 2.0" in meta["attributions"]
