"""Rendu panoramique et métriques d'impact : tests analytiques sur terrain synthétique."""

from __future__ import annotations

import math

import numpy as np
import pytest

from tests import synthetic
from vueterrain.domain import (
    Bbox,
    HorizonProfile,
    ImpactParams,
    ObjectShape,
    PanoramaSpec,
    SceneObject,
    Sector,
    SurfaceClass,
    Viewpoint,
)
from vueterrain.domain.protocols import ImpactEvaluator, PanoramaRenderer
from vueterrain.viewshed import PanoramaImpactEvaluator, RayMarchRenderer, impact_score

SPEC = PanoramaSpec()  # 3600 x 500, 0.1°/px, -20°..+30°
EYE = 1.1


def box(x: float, y: float, w: float = 3.0, d: float = 2.0, h: float = 2.0, rot: float = 0.0):
    return SceneObject(
        "abri", ObjectShape.BOX, x=x, y=y, width=w, depth=d, height=h, rotation_deg=rot, base_z=0.0
    )


def vp0(**kw) -> Viewpoint:
    return Viewpoint("P", 0.0, 0.0, eye_height=EYE, ground_z=0.0, **kw)


@pytest.fixture(scope="module")
def flat_scene():
    return synthetic.flat_scene(half_size=100.0, res=0.5)


@pytest.fixture(scope="module")
def renderer():
    return RayMarchRenderer()


@pytest.fixture(scope="module")
def flat_ref(flat_scene, renderer):
    return renderer.render(flat_scene, vp0(), SPEC)


def extent(mask: np.ndarray, spec: PanoramaSpec) -> tuple[float, float, float, float]:
    """(el_top, el_bottom) bords des pixels, et colonnes min/max (sans passage par 0)."""
    rows = np.where(mask.any(axis=1))[0]
    el_top = spec.el_max_deg - rows.min() * spec.el_res_deg
    el_bot = spec.el_max_deg - (rows.max() + 1) * spec.el_res_deg
    return el_top, el_bot, rows.min(), rows.max()


def test_protocols(renderer):
    assert isinstance(renderer, PanoramaRenderer)
    assert isinstance(PanoramaImpactEvaluator(), ImpactEvaluator)


def test_reference_flat_plane_classes_and_depth(flat_ref):
    ref = flat_ref
    assert ref.depth.shape == (SPEC.height, SPEC.width)
    assert ref.color is not None and ref.color.shape == (SPEC.height, SPEC.width, 3)
    el = SPEC.elevations()
    # Au-dessus de l'horizontale : ciel, profondeur infinie
    up = el > 0.1
    assert np.all(ref.ids[up] == SurfaceClass.SKY)
    assert np.all(np.isinf(ref.depth[up]))
    # À -10° : sol proche à 1,1/sin(10°) = 6,33 m
    r = int(np.argmin(np.abs(el - (-10.05))))
    expected = EYE / math.sin(math.radians(-el[r]))
    assert np.all(ref.ids[r] == SurfaceClass.NEAR_GROUND)
    assert np.allclose(ref.depth[r], expected, rtol=0.01)
    # Bord de scène (~100 à 141 m) : la limite sol/ciel est juste sous l'horizontale
    assert np.all(ref.ids[el < -1.0] == SurfaceClass.NEAR_GROUND)


def test_reference_a_box_angular_extent(flat_scene, renderer, flat_ref):
    """Test de référence (a) : plan + boîte de 2 m de haut à 10 m -> emprise = atan à ±0,5°."""
    D, w, d, h = 10.0, 3.0, 2.0, 2.0
    obj = box(D + d / 2, 0.0, w=d, d=w, h=h)  # plein est, face avant (3 m de large) à 10 m
    out = renderer.render(flat_scene, vp0(), SPEC, objects=[obj])
    mask = out.object_mask(0)
    assert mask.any()
    el_top, el_bot, _, _ = extent(mask, SPEC)
    exp_top = math.degrees(math.atan((h - EYE) / D))
    exp_bot = math.degrees(math.atan(-EYE / D))
    assert el_top == pytest.approx(exp_top, abs=0.5)
    assert el_bot == pytest.approx(exp_bot, abs=0.5)
    cols = np.where(mask.any(axis=0))[0]
    az_lo = cols.min() * SPEC.az_res_deg
    az_hi = (cols.max() + 1) * SPEC.az_res_deg
    half = math.degrees(math.atan((w / 2) / D))
    assert az_lo == pytest.approx(90.0 - half, abs=0.5)
    assert az_hi == pytest.approx(90.0 + half, abs=0.5)
    # Assertion resserrée : bords exacts au pixel près (0,1°) + marge d'arrondi
    for got, exp in ((el_top, exp_top), (el_bot, exp_bot), (az_lo, 90 - half), (az_hi, 90 + half)):
        assert got == pytest.approx(exp, abs=0.15)
    m = PanoramaImpactEvaluator().evaluate(flat_ref, out, [obj], vp0(), ImpactParams())[0]
    assert m.visible
    assert m.az_extent_deg == pytest.approx(2 * half, abs=0.5)
    assert m.el_extent_deg == pytest.approx(exp_top - exp_bot, abs=0.5)
    # Angle solide : celui d'un rectangle plan w x h vu de face à D (formule exacte)
    a, b1, b2 = w / 2, h - EYE, EYE

    def rect_sr(a_: float, b_: float) -> float:  # rectangle [0,a]x[0,b] à distance D
        return math.atan(a_ * b_ / (D * math.sqrt(D**2 + a_**2 + b_**2)))

    expected_sr = 2 * (rect_sr(a, b1) + rect_sr(a, b2))
    assert m.solid_angle_sr == pytest.approx(expected_sr, rel=0.03)
    # Pixels d'objet : profondeur cohérente avec la face avant
    assert np.nanmin(out.depth[mask]) == pytest.approx(D, abs=0.05)
    assert m.score > 0


def test_box_crossing_north_azimuth_wrap(flat_scene, renderer, flat_ref):
    """Objet à cheval sur l'azimut 0/360 : emprise correcte, pas ~360°."""
    obj = box(0.0, 11.0)  # plein nord, face de 3 m à 10 m
    out = renderer.render(flat_scene, vp0(), SPEC, objects=[obj])
    mask = out.object_mask(0)
    assert mask[:, 0].any() and mask[:, -1].any()
    m = PanoramaImpactEvaluator().evaluate(flat_ref, out, [obj], vp0(), ImpactParams())[0]
    half = math.degrees(math.atan(1.5 / 10.0))
    assert m.az_extent_deg == pytest.approx(2 * half, abs=0.5)


def test_cylinder_extent(flat_scene, renderer, flat_ref):
    pole = SceneObject("poteau", ObjectShape.CYLINDER, x=-20.0, y=0.0, height=3.0, radius=0.5)
    pole = pole.moved_to(-20.0, 0.0, base_z=0.0)
    out = renderer.render(flat_scene, vp0(), SPEC, objects=[pole])
    m = PanoramaImpactEvaluator().evaluate(flat_ref, out, [pole], vp0(), ImpactParams())[0]
    assert m.az_extent_deg == pytest.approx(2 * math.degrees(math.asin(0.5 / 20.0)), abs=0.2)
    cols = np.where(out.object_mask(0).any(axis=0))[0]
    assert 270.0 - 2 < cols.mean() * SPEC.az_res_deg < 270.0 + 2


def test_nearest_object_occludes_farther(flat_scene, renderer):
    near, far = box(0.0, -11.0), box(0.0, -21.0, w=8.0, h=1.5)
    out = renderer.render(flat_scene, vp0(), SPEC, objects=[near, far])
    c = int(round(180.0 / SPEC.az_res_deg))
    r = int(np.argmin(np.abs(SPEC.elevations() - 0.0)))
    assert out.ids[r, c] == SurfaceClass.OBJECT_BASE + 0
    # À 10° du sud, seule la grande boîte lointaine est visible
    c2 = int(round(170.0 / SPEC.az_res_deg))
    assert out.ids[r, c2] == SurfaceClass.OBJECT_BASE + 1


def test_composite_equals_full_render(flat_scene, renderer, flat_ref):
    obj = box(5.0, 12.0, rot=30.0)
    full = renderer.render(flat_scene, vp0(), SPEC, objects=[obj])
    comp = renderer.composite_objects(flat_ref, flat_scene, vp0(), [obj])
    assert np.array_equal(full.ids, comp.ids)
    assert np.allclose(full.depth, comp.depth, equal_nan=True)
    assert flat_ref.object_mask(0).sum() == 0  # la référence n'est pas modifiée


@pytest.fixture(scope="module")
def hill_scene():
    """P en (-60, 0), colline gaussienne de 15 m en (0, 0), plaine à z = 0."""
    dtm = synthetic.gaussian_hill(Bbox(-100, -50, 100, 50), 0.5, 0.0, 0.0, 15.0, 8.0)
    return synthetic.make_scene(dtm)


def test_reference_b_hill_hides_object(hill_scene, renderer):
    """Test de référence (b) : colline entre P et l'objet -> invisible, impact 0."""
    vp = Viewpoint("P", -60.0, 0.0, eye_height=EYE, ground_z=0.0)
    obj = SceneObject("abri", ObjectShape.BOX, 40.0, 0.0, 2.3, 3.0, 2.0, base_z=0.0)
    ref = renderer.render(hill_scene, vp, SPEC)
    out = renderer.render(hill_scene, vp, SPEC, objects=[obj])
    m = PanoramaImpactEvaluator().evaluate(ref, out, [obj], vp, ImpactParams())[0]
    assert not m.visible
    assert m.solid_angle_sr == 0.0
    assert m.score == 0.0
    assert m.landscape_masked_frac == 0.0 and m.horizon_masked_frac == 0.0
    # Contre-épreuve : même objet décalé hors de l'ombre de la colline -> visible
    obj2 = obj.moved_to(40.0, 40.0, base_z=0.0)
    out2 = renderer.render(hill_scene, vp, SPEC, objects=[obj2])
    m2 = PanoramaImpactEvaluator().evaluate(ref, out2, [obj2], vp, ImpactParams())[0]
    assert m2.visible and m2.score > 0


def test_reference_c_object_outside_sector(flat_scene, renderer):
    """Test de référence (c) : objet hors du secteur d'intérêt -> impact pondéré ~ 0."""
    vp = vp0(sectors=(Sector(150.0, 240.0, falloff_deg=30.0),))
    ref = renderer.render(flat_scene, vp, SPEC)
    north = box(0.0, 21.0, h=3.0)  # azimut ~0 : à 90° du bord du secteur
    out = renderer.render(flat_scene, vp, SPEC, objects=[north])
    m = PanoramaImpactEvaluator().evaluate(ref, out, [north], vp, ImpactParams())[0]
    assert m.visible and m.solid_angle_sr > 0
    assert m.sector_weight_mean == pytest.approx(0.0, abs=1e-9)
    assert m.score == pytest.approx(0.0, abs=0.5)
    assert m.landscape_masked_frac == pytest.approx(0.0, abs=1e-6)
    # Le même objet dans le secteur (azimut ~195°) a un impact net
    a = math.radians(195.0)
    inside = box(21.0 * math.sin(a), 21.0 * math.cos(a), h=3.0, rot=195.0)
    out2 = renderer.render(flat_scene, vp, SPEC, objects=[inside])
    m2 = PanoramaImpactEvaluator().evaluate(ref, out2, [inside], vp, ImpactParams())[0]
    assert m2.sector_weight_mean == pytest.approx(1.0)
    assert m2.score > 5.0
    assert m2.horizon_masked_frac > 0


def test_above_ground_and_far_horizon_classes(renderer):
    dtm = synthetic.flat(Bbox.around(0.0, 0.0, 50.0), 0.5)
    dsm = synthetic.flat(Bbox.around(0.0, 0.0, 50.0), 0.5)
    synthetic.add_block(dsm, -20, 20, 20, 22, 4.0)  # haie de 4 m au nord
    scene = synthetic.make_scene(dtm, dsm)
    az = np.arange(3600) * 0.1
    prof = HorizonProfile("P", az, np.full(3600, 2.0), np.full(3600, 15_000.0))
    out = renderer.render(scene, vp0(), SPEC, horizon=prof)
    r_hedge = int(np.argmin(np.abs(SPEC.elevations() - 3.0)))
    assert out.ids[r_hedge, 5] == SurfaceClass.ABOVE_GROUND
    assert out.depth[r_hedge, 5] == pytest.approx(20.0 / math.cos(math.radians(3.05)), rel=0.03)
    r = int(np.argmin(np.abs(SPEC.elevations() - 1.0)))
    south = int(round(180.0 / SPEC.az_res_deg))
    assert out.ids[r, south] == SurfaceClass.FAR_HORIZON
    assert out.depth[r, south] == pytest.approx(15_000.0, rel=0.01)
    assert out.ids[int(np.argmin(np.abs(SPEC.elevations() - 2.5))), south] == SurfaceClass.SKY


def test_far_dem_used_when_no_horizon(renderer):
    """Sans profil fourni, `scene.far_dem` alimente FAR_HORIZON (au-delà de la scène)."""
    near = synthetic.flat(Bbox.around(0.0, 0.0, 50.0), 0.5)
    far, _ = synthetic.cone_at_distance(3000.0, 90.0, 400.0, 800.0, res=10.0)
    scene = synthetic.make_scene(near, far_dem=far)
    out = renderer.render(scene, vp0(), SPEC, with_color=False)
    assert out.color is None
    el_peak = math.degrees(math.atan((400.0 - 1.1) / 3000.0))
    c = int(round(90.0 / SPEC.az_res_deg))
    r = int(np.argmin(np.abs(SPEC.elevations() - (el_peak - 1.0))))
    assert out.ids[r, c] == SurfaceClass.FAR_HORIZON
    assert out.ids[r, 0] == SurfaceClass.SKY  # au nord : pas de relief


def test_impact_score_formula():
    p = ImpactParams()
    assert impact_score(0.0, 0.0, 0.0, p) == 0.0
    sat = p.solid_angle_saturation_sr
    assert impact_score(sat, sat, 1e9, p) == pytest.approx(100.0)
    only_sa = impact_score(sat, 0.0, 0.0, p)
    assert only_sa == pytest.approx(100.0 * p.w_solid_angle / 1.0)
    assert impact_score(sat / 2, 0.0, 0.0, p) == pytest.approx(only_sa / 2)


@pytest.mark.slow
def test_benchmark_400x400(renderer):
    """Grille 400 x 400 à 0,5 m, panorama 3600 x 500 avec couleur (cf. ADR 0003).

    Terrain : z = 3·sin(x/17)·cos(y/23) + 0,02·x (ondulations ±3 m, pente 2 %), sans sursol ni
    relief lointain. Mesuré 0,6–0,9 s (4 vCPU) ; garde-fou 4 s (marge ×4 pour machine chargée).
    """
    import time

    bb = Bbox.around(0.0, 0.0, 100.0)
    dtm = synthetic.raster_from_function(
        bb, 0.5, lambda X, Y: 3.0 * np.sin(X / 17.0) * np.cos(Y / 23.0) + 0.02 * X
    )
    scene = synthetic.make_scene(dtm)
    vp = Viewpoint("P", 0.0, 0.0, ground_z=float(scene.ground_z(0.0, 0.0)))
    t = time.perf_counter()
    out = renderer.render(scene, vp, SPEC)
    elapsed = time.perf_counter() - t
    assert out.ids.shape == (500, 3600)
    assert elapsed < 4.0, f"rendu de référence trop lent : {elapsed:.2f} s"


def test_full_turn_with_non_dividing_step(flat_scene, renderer):
    """Pas 0,13° : 2769 colonnes = 359,97° mais c'est un tour complet (az_span_deg = 360)."""
    from vueterrain.viewshed import is_full_turn

    spec = PanoramaSpec(0.13, 0.13, -20.0, 30.0)
    assert spec.width * spec.az_res_deg < 360.0
    assert is_full_turn(spec)
    assert not is_full_turn(PanoramaSpec(az_span_deg=359.9))
    obj = box(0.0, 11.0)  # à cheval sur le nord
    ref = renderer.render(flat_scene, vp0(), spec)
    out = renderer.render(flat_scene, vp0(), spec, objects=[obj])
    mask = out.object_mask(0)
    assert mask[:, 0].any() and mask[:, -1].any()
    m = PanoramaImpactEvaluator().evaluate(ref, out, [obj], vp0(), ImpactParams())[0]
    half = math.degrees(math.atan(1.5 / 10.0))
    assert m.az_extent_deg == pytest.approx(2 * half, abs=0.5)
