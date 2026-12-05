"""Vue humaine du secteur (ADR 0011) et relief « sol nu » : tests sur terrain synthétique."""

from __future__ import annotations

import math

import numpy as np
import pytest
from PIL import Image

from tests import synthetic
from vueterrain.domain import (
    Bbox,
    ImpactParams,
    ObjectShape,
    PanoramaSpec,
    SceneObject,
    Sector,
    SurfaceClass,
    Viewpoint,
)
from vueterrain.viewshed import (
    PanoramaImpactEvaluator,
    ProjectionHeatmapComputer,
    RayMarchRenderer,
)
from vueterrain.viewshed.view import (
    DEFAULT_VIEW_EL_MAX_DEG,
    DEFAULT_VIEW_EL_MIN_DEG,
    DEFAULT_VIEW_RES_DEG,
    RELIEF_MODES,
    ViewFrame,
    bare_earth_scene,
    first_visible_object_azimuth,
    render_scene_for,
    validate_relief,
    validate_view_field,
    view_frames,
    view_spec,
)

EYE = 1.1


def vp0(**kw: object) -> Viewpoint:
    return Viewpoint("P", 0.0, 0.0, eye_height=EYE, ground_z=0.0, **kw)  # type: ignore[arg-type]


def box(x: float, y: float, h: float = 2.0) -> SceneObject:
    return SceneObject(
        "abri", ObjectShape.BOX, x=x, y=y, width=3.0, depth=2.0, height=h, base_z=0.0
    )


# ----------------------------------------------------------------------------- cadrage
def test_defaults() -> None:
    assert (DEFAULT_VIEW_EL_MIN_DEG, DEFAULT_VIEW_EL_MAX_DEG) == (-20.0, 25.0)
    assert 0.04 <= DEFAULT_VIEW_RES_DEG <= 0.05
    assert RELIEF_MODES == ("sol", "sursol")


def test_frame_from_sector_with_margin() -> None:
    v = vp0(sectors=(Sector(135.0, 215.0),))
    (f,) = view_frames(v)
    assert isinstance(f, ViewFrame)
    assert f.az_start_deg == pytest.approx(130.0) and f.az_span_deg == pytest.approx(90.0)
    assert f.suffix == "" and f.sector == v.sectors[0]
    assert f.center_deg == pytest.approx(175.0)


def test_frame_crossing_north_and_second_sector() -> None:
    v = vp0(sectors=(Sector(350.0, 20.0), Sector(90.0, 100.0)))
    f1, f2 = view_frames(v, margin_deg=2.0)
    assert f1.az_start_deg == pytest.approx(348.0) and f1.az_span_deg == pytest.approx(34.0)
    assert f2.suffix == "_s2" and f2.az_start_deg == pytest.approx(88.0)
    assert f2.az_span_deg == pytest.approx(14.0)


def test_frame_full_circle_sector_is_capped() -> None:
    (f,) = view_frames(vp0(sectors=(Sector(0.0, 360.0),)))
    assert f.az_span_deg == pytest.approx(360.0)


def test_frame_without_sector_centered_on_object_else_south() -> None:
    (f,) = view_frames(vp0())
    assert f.center_deg == pytest.approx(180.0) and f.az_span_deg == pytest.approx(90.0)
    assert f.sector is None
    (g,) = view_frames(vp0(), default_center_deg=10.0)
    assert g.az_start_deg == pytest.approx(325.0)  # 10 - 45, modulo 360


@pytest.mark.parametrize(
    ("lo", "hi"),
    [(0.0, 25.0), (-20.0, 0.0), (5.0, 10.0), (-61.0, 20.0), (-20.0, 61.0), (10.0, -10.0)],
)
def test_validate_view_field_rejects(lo: float, hi: float) -> None:
    with pytest.raises(ValueError):
        validate_view_field(lo, hi)


def test_validate_relief() -> None:
    assert validate_relief("sol") == "sol" and validate_relief("SURSOL") == "sursol"
    with pytest.raises(ValueError):
        validate_relief("mns")


def test_view_spec_equidistant() -> None:
    f = ViewFrame(130.0, 90.0)
    s = view_spec(f)
    assert s.az_res_deg == s.el_res_deg == DEFAULT_VIEW_RES_DEG
    assert (s.el_min_deg, s.el_max_deg) == (-20.0, 25.0)
    assert s.az_start_deg == 130.0 and s.az_span_deg == 90.0
    assert s.width == pytest.approx(90.0 / DEFAULT_VIEW_RES_DEG, abs=1)
    assert s.width >= 1800  # ~2000 px pour 90°


# ----------------------------------------------------------------------------- rendu partiel
@pytest.fixture(scope="module")
def hill_scene():
    bb = Bbox.around(0.0, 0.0, 60.0)
    dtm = synthetic.gaussian_hill(bb, 0.5, 0.0, -30.0, 4.0, 6.0)
    return synthetic.make_scene(dtm)


@pytest.mark.parametrize(("az0", "span"), [(150.0, 60.0), (340.0, 40.0)])
def test_partial_render_matches_full_columns(hill_scene, az0: float, span: float) -> None:
    """Le moteur respecte az_start/az_span : les colonnes égalent celles du 360°."""
    r = RayMarchRenderer()
    full = PanoramaSpec(0.5, 0.5, -20.0, 20.0)
    part = PanoramaSpec(0.5, 0.5, -20.0, 20.0, az_start_deg=az0, az_span_deg=span)
    objs = [box(1.0, -12.0), box(0.5, 10.0)]  # au sud (derrière la butte) et au nord
    a = r.render(hill_scene, vp0(), full, objs)
    b = r.render(hill_scene, vp0(), part, objs)
    c0 = int(round(az0 / 0.5))
    cols = np.mod(np.arange(c0, c0 + part.width), full.width)
    np.testing.assert_array_equal(b.ids, a.ids[:, cols])
    np.testing.assert_allclose(b.depth, a.depth[:, cols], rtol=1e-5)


def test_first_visible_object_azimuth(hill_scene) -> None:
    r = RayMarchRenderer()
    spec = PanoramaSpec(0.5, 0.5, -20.0, 20.0)
    ref = r.render(hill_scene, vp0(), spec)
    assert first_visible_object_azimuth(ref) is None
    a = math.radians(100.0)
    after = r.composite_objects(ref, hill_scene, vp0(), [box(20 * math.sin(a), 20 * math.cos(a))])
    az = first_visible_object_azimuth(after)
    assert az is not None and az == pytest.approx(100.0, abs=1.0)


# ----------------------------------------------------------------------------- relief sol
@pytest.fixture(scope="module")
def hedge_scene():
    """Plaine, haie de 4 m (sursol) à 10 m au sud, entre l'œil et un abri à 20 m."""
    dtm = synthetic.flat(Bbox.around(0.0, 0.0, 50.0), 0.5)
    dsm = synthetic.flat(Bbox.around(0.0, 0.0, 50.0), 0.5)
    synthetic.add_block(dsm, -15.0, -11.0, 15.0, -9.0, 4.0)
    return synthetic.make_scene(dtm, dsm)


def test_bare_earth_scene(hedge_scene) -> None:
    bare = bare_earth_scene(hedge_scene)
    np.testing.assert_array_equal(bare.dsm.data, hedge_scene.dtm.data)
    assert float(bare.canopy_height().data.max()) == 0.0
    assert hedge_scene.canopy_height().data.max() > 3.0  # l'original n'est pas modifié
    assert render_scene_for(hedge_scene, "sursol") is hedge_scene
    assert render_scene_for(hedge_scene, "sol").dsm.data.max() == 0.0


def test_sol_mode_ignores_hedge_for_render_and_metrics(hedge_scene) -> None:
    r, ev = RayMarchRenderer(), PanoramaImpactEvaluator()
    spec = PanoramaSpec(0.2, 0.2, -20.0, 20.0)
    obj = box(0.0, -20.0, h=2.5)
    scores = {}
    for mode in RELIEF_MODES:
        sc = render_scene_for(hedge_scene, mode)
        ref = r.render(sc, vp0(), spec)
        after = r.composite_objects(ref, sc, vp0(), [obj])
        m = ev.evaluate(ref, after, [obj], vp0(), ImpactParams())[0]
        scores[mode] = m
        if mode == "sol":
            assert not (ref.ids == SurfaceClass.ABOVE_GROUND).any()
    assert scores["sol"].visible and not scores["sursol"].visible


def test_heatmap_sol_keeps_real_surface_exclusion(hedge_scene) -> None:
    """Mode sol : scores sur le MNT, mais pas de position candidate dans la haie (vrai MNS)."""
    bare = bare_earth_scene(hedge_scene)
    r = RayMarchRenderer()
    spec = PanoramaSpec(0.5, 0.5, -20.0, 20.0)
    v = vp0()
    ref = r.render(bare, v, spec)
    tpl = SceneObject("abri", ObjectShape.BOX, 0.0, -20.0, height=2.0, width=2.0, depth=2.0)
    comp = ProjectionHeatmapComputer(renderer=r, n_validate=2)
    hm_bare = comp.compute(bare, tpl, [v], [ref], ImpactParams(), step_m=2.0)
    assert "sursol" not in hm_bare.excluded_reasons
    hm = comp.compute(
        bare, tpl, [v], [ref], ImpactParams(), step_m=2.0, exclusion_scene=hedge_scene
    )
    assert hm.excluded_reasons.get("sursol", 0) > 0
    # même score que sans exclusion là où la position reste valide
    a, b = hm.raster.data, hm_bare.raster.data
    ok = np.isfinite(a)
    np.testing.assert_allclose(a[ok], b[ok])


# ----------------------------------------------------------------------------- image
def test_human_view_image(hill_scene) -> None:
    from vueterrain.analysis.images import human_view_image
    from vueterrain.viewshed.render import NATURAL_STYLE

    r = RayMarchRenderer(style=NATURAL_STYLE)
    spec = view_spec(ViewFrame(130.0, 90.0), res_deg=0.25)
    buf = r.render(hill_scene, vp0(), spec)
    assert buf.color is not None
    img = human_view_image(buf, "pv P – œil 1,10 m", ["© IGN – Licence Ouverte Etalab 2.0"])
    assert isinstance(img, Image.Image)
    assert img.width == spec.width and img.height > spec.height
    # le haut de l'image est le ciel du rendu (pas de marge ni d'axe au-dessus)
    top = np.asarray(img)[0, spec.width // 2]
    np.testing.assert_array_equal(top, buf.color[0, spec.width // 2])


def test_ground_ortho_recolors_above_ground_only(hedge_scene) -> None:
    from dataclasses import replace

    from vueterrain.domain import GeoTransform, Raster
    from vueterrain.viewshed.view import ground_ortho

    rgb = np.zeros((500, 500, 3), np.uint8)
    rgb[...] = (40, 160, 40)  # herbe
    X, Y = np.meshgrid(-50 + 0.2 * (np.arange(500) + 0.5), 50 - 0.2 * (np.arange(500) + 0.5))
    hedge = (np.abs(X) <= 15) & (Y >= -11) & (Y <= -9)
    rgb[hedge] = (200, 30, 30)  # « toit » rouge sur la haie
    sc = replace(hedge_scene, ortho=Raster(rgb, GeoTransform(-50.0, 50.0, 0.2)))
    g = ground_ortho(sc)
    inner = (np.abs(X) <= 14) & (Y >= -10.6) & (Y <= -9.4)
    assert np.abs(g.data[inner].astype(int) - (40, 160, 40)).max() <= 2
    far = (np.abs(X) > 16) | (Y < -12) | (Y > -8)
    np.testing.assert_array_equal(g.data[far], rgb[far])  # le sol est intact
    assert bare_earth_scene(sc).ortho is not None
    assert bare_earth_scene(sc, recolor_ortho=False).ortho is sc.ortho
