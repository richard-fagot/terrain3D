"""Carte de chaleur (projection des coins, sans re-rendu) sur terrain synthétique."""

from __future__ import annotations

import math

import numpy as np
import pytest

from tests import synthetic
from vueterrain.domain import (
    Bbox,
    ImpactParams,
    ObjectShape,
    PanoramaSpec,
    SceneObject,
    Sector,
    Viewpoint,
)
from vueterrain.domain.protocols import HeatmapComputer
from vueterrain.viewshed import PanoramaImpactEvaluator, ProjectionHeatmapComputer, RayMarchRenderer
from vueterrain.viewshed.heatmap import footprint_points

SPEC = PanoramaSpec()
SHELTER = SceneObject("abri", ObjectShape.BOX, 0.0, 0.0, height=2.3, width=3.0, depth=2.0)


def value_at(result, x: float, y: float) -> float:
    r, c = result.raster.transform.xy_to_rc(x, y)
    return float(result.raster.data[int(round(float(r))), int(round(float(c)))])


@pytest.fixture(scope="module")
def hill_case():
    """P en (-50, 0) ; colline gaussienne (15 m) en (0, 0) ; haie de 3 m au sud."""
    bb = Bbox(-60, -40, 60, 40)
    dtm = synthetic.gaussian_hill(bb, 0.5, 0.0, 0.0, 15.0, 7.0)
    dsm = synthetic.gaussian_hill(bb, 0.5, 0.0, 0.0, 15.0, 7.0)
    synthetic.add_block(dsm, -20, -35, 20, -33, 3.0)
    scene = synthetic.make_scene(dtm, dsm)
    vp = Viewpoint("P", -50.0, 0.0, eye_height=1.1, ground_z=0.0)
    renderer = RayMarchRenderer()
    ref = renderer.render(scene, vp, SPEC, with_color=False)
    hm = ProjectionHeatmapComputer(renderer=renderer)
    res = hm.compute(scene, SHELTER, [vp], [ref], ImpactParams())
    return scene, vp, ref, renderer, res


def test_protocol():
    assert isinstance(ProjectionHeatmapComputer(), HeatmapComputer)


def test_hidden_position_better_than_open_view(hill_case):
    _, _, _, _, res = hill_case
    hidden = value_at(res, 35.0, 0.0)  # derrière la colline
    open_view = value_at(res, -30.0, 20.0)  # en pleine vue, à 28 m
    assert not math.isnan(hidden) and not math.isnan(open_view)
    assert hidden < 1.0
    assert open_view > 10.0
    assert hidden < open_view


def test_exclusions(hill_case):
    _, _, _, _, res = hill_case
    assert res.raster.res == pytest.approx(1.0)
    assert res.raster.shape == (80, 120)
    assert math.isnan(value_at(res, 5.0, 0.0))  # flanc de colline (pente > 15 %)
    assert math.isnan(value_at(res, 0.0, -34.0))  # haie (sursol)
    assert math.isnan(value_at(res, -50.0, 0.0))  # sur le point de vue
    assert res.excluded_reasons.get("pente", 0) > 0
    assert res.excluded_reasons.get("sursol", 0) > 0
    assert np.isfinite(res.raster.data).sum() > 5000


def test_best_positions_validated(hill_case):
    _, _, _, _, res = hill_case
    assert len(res.best) == 5
    for b in res.best:
        assert b.validated_score is not None
        assert b.score < 1.0 and b.validated_score < 1.0
    assert res.object_id == "abri"


def test_projection_matches_full_render(hill_case):
    """Le score estimé par projection des coins suit le score du rendu complet."""
    scene, vp, ref, renderer, res = hill_case
    ev = PanoramaImpactEvaluator()
    for x, y in [(-29.5, 20.5), (-19.5, -14.5), (-44.5, 24.5), (20.5, 30.5)]:
        obj = SHELTER.moved_to(x, y, base_z=scene.ground_z(x, y))
        out = renderer.composite_objects(ref, scene, vp, [obj], with_color=False)
        full = ev.evaluate(ref, out, [obj], vp, ImpactParams())[0].score
        est = value_at(res, x, y)
        assert est == pytest.approx(full, abs=max(3.0, 0.15 * full))


def test_heatmap_north_wrap_and_multi_viewpoint():
    """Objet au nord du PV (passage 0/360) ; multi-PV = moyenne pondérée par `weight`."""
    scene = synthetic.flat_scene(half_size=20.0, res=0.5)
    renderer = RayMarchRenderer()
    v1 = Viewpoint("A", 0.0, -15.0, ground_z=0.0, weight=3.0)
    v2 = Viewpoint("B", 0.0, 15.0, ground_z=0.0, weight=1.0)
    r1 = renderer.render(scene, v1, SPEC, with_color=False)
    r2 = renderer.render(scene, v2, SPEC, with_color=False)
    hm = ProjectionHeatmapComputer(renderer=renderer)
    p = ImpactParams()
    s1 = hm.compute(scene, SHELTER, [v1], [r1], p)
    s2 = hm.compute(scene, SHELTER, [v2], [r2], p)
    both = hm.compute(scene, SHELTER, [v1, v2], [r1, r2], p)
    expected = (3.0 * s1.raster.data + 1.0 * s2.raster.data) / 4.0
    assert np.allclose(both.raster.data, expected, equal_nan=True)
    # Position plein nord de A (azimut 0) : estimation = rendu complet
    obj = SHELTER.moved_to(0.5, -4.5, base_z=0.0)
    out = renderer.composite_objects(r1, scene, v1, [obj], with_color=False)
    assert out.object_mask(0)[:, 0].any() and out.object_mask(0)[:, -1].any()
    full = PanoramaImpactEvaluator().evaluate(r1, out, [obj], v1, p)[0].score
    assert value_at(s1, 0.5, -4.5) == pytest.approx(full, abs=max(3.0, 0.1 * full))
    assert full > 20.0


def test_above_ground_exclusion_uses_whole_footprint():
    """Un poteau (0,5 m) sous l'emprise, loin des 9 points de contrôle historiques, exclut."""
    bb = Bbox(-20, -20, 20, 20)
    dtm = synthetic.flat(bb, 0.5)
    dsm = synthetic.flat(bb, 0.5)
    # candidat centré en (10.5, 5.5) ; poteau en (+0,75 ; +0,5) relatif (hors coins/milieux)
    synthetic.add_block(dsm, 11.0, 5.75, 11.5, 6.25, 3.0)
    scene = synthetic.make_scene(dtm, dsm)
    vp = Viewpoint("P", -15.0, -15.0, ground_z=0.0)
    renderer = RayMarchRenderer()
    ref = renderer.render(scene, vp, SPEC, with_color=False)
    res = ProjectionHeatmapComputer(renderer=renderer, n_validate=0).compute(
        scene, SHELTER, [vp], [ref], ImpactParams()
    )
    assert math.isnan(value_at(res, 10.5, 5.5))
    assert not math.isnan(value_at(res, 5.5, -5.5))
    pts = footprint_points(SHELTER, 0.25)
    assert pts[:, 0].min() == pytest.approx(-1.5) and pts[:, 1].max() == pytest.approx(1.0)
    assert len(pts) > 50


def test_ties_broken_by_occlusion_margin(hill_case):
    """Positions ex æquo (score nul derrière la colline) : la mieux cachée d'abord."""
    scene, vp, ref, renderer, res = hill_case
    hm = ProjectionHeatmapComputer(renderer=renderer)
    quad = SHELTER.moved_to(0.0, 0.0, base_z=0.0).bounding_corners()[:4, :2]
    xs = np.array([b.x for b in res.best])
    ys = np.array([b.y for b in res.best])
    zs = np.array([scene.ground_z(x, y) for x, y in zip(xs, ys, strict=True)])
    _, margin = hm.project_details(xs, ys, zs, quad, SHELTER.height, vp, ref, ImpactParams())
    zero = np.array([b.validated_score == 0.0 for b in res.best])
    assert zero.sum() >= 2
    m0 = margin[zero]
    assert np.all(np.diff(m0) <= 1e-9)
    assert m0[0] > 0  # caché avec une réserve angulaire


def test_viewpoint_outside_grid_warns():
    scene = synthetic.flat_scene(half_size=20.0, res=0.5)
    vp = Viewpoint("P", 50.0, 0.0, ground_z=0.0)
    with pytest.warns(UserWarning, match="hors de la grille"):
        RayMarchRenderer().render(scene, vp, PanoramaSpec(az_res_deg=1.0, el_res_deg=1.0))


def _slope_case(fn, max_slope=15.0):
    bb = Bbox(0, 0, 40, 40)
    dtm = synthetic.raster_from_function(bb, 0.5, fn)
    scene = synthetic.make_scene(dtm)
    vp = Viewpoint("P", 2.0, 2.0, ground_z=float(scene.ground_z(2.0, 2.0)))
    renderer = RayMarchRenderer()
    ref = renderer.render(scene, vp, PanoramaSpec(az_res_deg=1.0, el_res_deg=1.0), with_color=False)
    res = ProjectionHeatmapComputer(renderer=renderer, n_validate=0).compute(
        scene, SHELTER, [vp], [ref], ImpactParams(), max_slope_pct=max_slope
    )
    return res


def test_slope_by_fitted_plane():
    """Pente = plan ajusté sur l'emprise : le micro-relief ne suffit pas à exclure."""
    # Damier ±8 cm au pas de 0,5 m : pente locale ~30 %, plan moyen horizontal
    micro = _slope_case(
        lambda X, Y: 0.08 * np.sign(np.sin(np.pi * X / 0.5 + 0.1) * np.sin(np.pi * Y / 0.5 + 0.1))
    )
    assert micro.excluded_reasons.get("pente", 0) == 0
    steep = _slope_case(lambda X, Y: 0.20 * X)
    assert steep.excluded_reasons.get("pente", 0) > 0.85 * steep.raster.data.size
    assert not np.isfinite(steep.raster.data).any()  # tout est exclu (pente ou bord)
    gentle = _slope_case(lambda X, Y: 0.10 * X + 0.0 * Y)
    assert gentle.excluded_reasons.get("pente", 0) == 0


def test_best_in_sector_added_when_top_is_outside():
    """Top 5 hors secteur (tout est caché ailleurs) : la meilleure position du secteur suit."""
    scene = synthetic.flat_scene(half_size=30.0, res=0.5)
    vp = Viewpoint("P", 0.0, 0.0, ground_z=0.0, sectors=(Sector(170.0, 190.0, 5.0),))
    renderer = RayMarchRenderer()
    ref = renderer.render(scene, vp, PanoramaSpec(az_res_deg=0.5, el_res_deg=0.5), with_color=False)
    res = ProjectionHeatmapComputer(renderer=renderer).compute(
        scene, SHELTER, [vp], [ref], ImpactParams()
    )
    assert len(res.best) == 6
    assert not any(b.in_sector for b in res.best[:5])
    last = res.best[-1]
    assert last.in_sector and last.validated_score is not None and last.validated_score > 0
    assert all(b.occlusion_margin_deg is not None for b in res.best)
    # séparation minimale de 10 m entre les positions du top 5
    for i, a in enumerate(res.best[:5]):
        for b in res.best[i + 1 : 5]:
            assert math.hypot(a.x - b.x, a.y - b.y) >= 10.0


def test_full_turn_reference_with_non_dividing_step():
    """Référence 360° au pas 0,13° (2769 col. = 359,97°) acceptée ; cadrage partiel refusé."""
    bb = Bbox(-20, -20, 20, 20)
    scene = synthetic.make_scene(synthetic.flat(bb, 1.0), synthetic.flat(bb, 1.0))
    vp = Viewpoint("P", -15.0, -15.0, ground_z=0.0)
    renderer = RayMarchRenderer()
    hm = ProjectionHeatmapComputer(renderer=renderer, n_validate=0)
    spec = PanoramaSpec(0.13, 0.13, -20.0, 30.0)
    ref = renderer.render(scene, vp, spec, with_color=False)
    res = hm.compute(scene, SHELTER, [vp], [ref], ImpactParams(), step_m=5.0)
    assert np.isfinite(res.raster.data).any()
    part = renderer.render(scene, vp, PanoramaSpec(az_span_deg=359.0), with_color=False)
    with pytest.raises(ValueError, match="360"):
        hm.compute(scene, SHELTER, [vp], [part], ImpactParams(), step_m=5.0)
