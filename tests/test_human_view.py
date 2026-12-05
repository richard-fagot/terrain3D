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
    assert np.abs(g.data[inner].astype(int) - (40, 160, 40)).max() <= 25  # + texture
    far = (np.abs(X) > 16) | (Y < -12) | (Y > -8)
    np.testing.assert_array_equal(g.data[far], rgb[far])  # le sol est intact
    assert bare_earth_scene(sc).ortho is not None
    assert bare_earth_scene(sc, recolor_ortho=False).ortho is sc.ortho


# ------------------------------------------------------------------- objets, vue partielle
def _box_at(az_deg: float, dist: float = 20.0, w: float = 1.0) -> SceneObject:
    a = math.radians(az_deg)
    return SceneObject(
        "o",
        ObjectShape.BOX,
        x=dist * math.sin(a),
        y=dist * math.cos(a),
        width=w,
        depth=1.0,
        height=3.0,
        base_z=0.0,
    )


@pytest.fixture(scope="module")
def flat_scene():
    return synthetic.make_scene(synthetic.flat(Bbox.around(0.0, 0.0, 60.0), 0.5))


@pytest.mark.parametrize(
    ("az_obj", "az0", "span", "w"),
    [
        (13.8, 337.0, 56.0, 1.0),  # au-delà du nord, span ne divisant pas 360
        (10.0, 340.0, 70.0, 1.0),
        (350.0, 340.0, 70.0, 1.0),  # avant le nord
        (200.0, 150.0, 70.0, 1.0),  # ouest (atan2 < 0)
        (200.0, 150.0, 100.0, 1.0),
        (200.0, 150.0, 90.0, 1.0),
        (300.0, 250.0, 56.0, 1.0),
        (337.0, 337.0, 56.0, 4.0),  # à cheval sur le bord gauche du cadrage
        (33.0, 337.0, 56.0, 4.0),  # à cheval sur le bord droit
        (150.0, 150.0, 100.0, 4.0),  # à cheval sur le bord gauche, à l'ouest... du sud
        (100.0, 337.0, 56.0, 1.0),  # hors cadrage
    ],
)
def test_partial_composite_matches_full(
    flat_scene, az_obj: float, az0: float, span: float, w: float
) -> None:
    """Objets composités sur une vue partielle = colonnes du 360° recadré, quel que soit
    le cadrage (span ne divisant pas 360, passage par le nord, objet à cheval)."""
    r = RayMarchRenderer()
    res = 0.1
    obj = _box_at(az_obj, w=w)
    full = PanoramaSpec(res, res, -10.0, 10.0)
    part = PanoramaSpec(res, res, -10.0, 10.0, az_start_deg=az0, az_span_deg=span)
    fb = r.composite_objects(r.render(flat_scene, vp0(), full), flat_scene, vp0(), [obj], False)
    pb = r.composite_objects(r.render(flat_scene, vp0(), part), flat_scene, vp0(), [obj], False)
    c0 = int(round(az0 / res))
    cols = np.mod(np.arange(c0, c0 + part.width), full.width)
    np.testing.assert_array_equal(pb.ids, fb.ids[:, cols])
    np.testing.assert_allclose(pb.depth, fb.depth[:, cols], rtol=1e-6)
    inside = (az_obj - az0) % 360.0 < span
    if inside:
        assert (pb.ids >= SurfaceClass.OBJECT_BASE).any()


def test_view_after_differs_from_before_and_matches_full(hill_scene) -> None:
    """Intégration : vue humaine partielle colorée (cadrage d'un secteur 150°+100° et
    337°+56°) ; l'objet visible change la vue, ses pixels = ceux du 360° recadré."""
    from vueterrain.viewshed.render import NATURAL_STYLE

    r = RayMarchRenderer(style=NATURAL_STYLE)
    for az_obj, sector in ((175.0, Sector(150.0, 250.0)), (10.0, Sector(340.0, 30.0))):
        v = vp0(sectors=(sector,))
        (fr,) = view_frames(v, 3.0, 180.0)
        spec = view_spec(fr, res_deg=0.25)
        full = PanoramaSpec(0.25, 0.25, spec.el_min_deg, spec.el_max_deg)
        obj = _box_at(az_obj, dist=8.0)
        before = r.render(hill_scene, v, spec)
        after = r.composite_objects(before, hill_scene, v, [obj])
        assert before.color is not None and after.color is not None
        assert (after.ids >= SurfaceClass.OBJECT_BASE).any()
        assert not np.array_equal(before.color, after.color)
        f_after = r.composite_objects(r.render(hill_scene, v, full), hill_scene, v, [obj])
        c0 = int(round(spec.az_start_deg / 0.25))
        cols = np.mod(np.arange(c0, c0 + spec.width), full.width)
        np.testing.assert_array_equal(after.ids, f_after.ids[:, cols])


def test_heatmap_rejects_partial_reference(flat_scene) -> None:
    """La carte de chaleur projette sur un tour complet : une référence partielle est refusée."""
    r = RayMarchRenderer()
    part = PanoramaSpec(0.5, 0.5, -10.0, 10.0, az_start_deg=337.0, az_span_deg=56.0)
    ref = r.render(flat_scene, vp0(), part)
    tpl = SceneObject("abri", ObjectShape.BOX, 0.0, 20.0, height=2.0, width=2.0, depth=2.0)
    with pytest.raises(ValueError, match="360"):
        ProjectionHeatmapComputer(renderer=r).compute(
            flat_scene, tpl, [vp0()], [ref], ImpactParams(), step_m=5.0
        )


def test_metrics_partial_view_az_extent(flat_scene) -> None:
    """Étendue azimutale sur une vue partielle : linéaire (pas de repliement sur la largeur)."""
    from vueterrain.viewshed.metrics import ReferenceStats

    r, ev = RayMarchRenderer(), PanoramaImpactEvaluator()
    part = PanoramaSpec(0.5, 0.5, -10.0, 10.0, az_start_deg=337.0, az_span_deg=56.0)
    objs = [_box_at(338.0, dist=10.0), _box_at(32.0, dist=10.0)]
    ref = r.render(flat_scene, vp0(), part)
    after = r.composite_objects(ref, flat_scene, vp0(), objs, with_color=False)
    mask = after.ids >= SurfaceClass.OBJECT_BASE  # deux pièces, une à chaque bord
    stats = ReferenceStats.from_reference(ref, vp0(), ImpactParams())
    m = ev.evaluate_mask(mask, "o", "P", stats, ImpactParams())
    assert m.az_extent_deg > 50.0


def test_view_title_no_duplicate_eye_height() -> None:
    from vueterrain.analysis.run import _view_title

    fr = ViewFrame(337.0, 56.0, Sector(340.0, 30.0))
    t = _view_title(vp0(label="terrasse (œil 1,10 m)"), fr, "sol")
    assert t.count("œil") == 1 and "1,10 m" in t
    t = _view_title(vp0(label="terrasse"), fr, "sol")
    assert "œil à 1,10 m" in t and "340°–30°" in t
    for label in ("terrasse (oeil 1,10 m)", "Œil 1,10 m", "OEIL 1,1 m", "ŒIL 1,1 m"):
        t = _view_title(vp0(label=label), fr, "sol")
        assert "œil à" not in t, label


def test_human_view_band_scales_with_width(hill_scene) -> None:
    """Bandeau (titre, attributions) lisible une fois l'image réduite à ~1100 px."""
    from vueterrain.analysis.images import VIEW_BAND_BG, human_view_image
    from vueterrain.viewshed.render import NATURAL_STYLE

    r = RayMarchRenderer(style=NATURAL_STYLE)
    heights = {}
    for res_deg in (0.1, 0.05):  # 900 px et 1800 px de large
        spec = view_spec(ViewFrame(130.0, 90.0), -5.0, 5.0, res_deg=res_deg)
        buf = r.render(hill_scene, vp0(), spec)
        img = np.asarray(human_view_image(buf, "titre", ["© IGN – Licence Ouverte Etalab 2.0"]))
        band = img[spec.height :, : spec.width // 3]
        ink = (np.abs(band.astype(int) - VIEW_BAND_BG).sum(-1) > 60).any(1)
        rows = np.nonzero(ink)[0]
        last = rows[-1]
        start = last
        while start - 1 in rows:
            start -= 1
        heights[spec.width] = (last - start + 1, last + 1 - 0)
    (h_small, _), (h_big, _) = heights[900], heights[1800]
    assert h_big >= 1.4 * h_small  # police ∝ largeur au-delà de ~1100 px
    assert h_big * 1100 / 1800 >= 7  # ≥ 7 px de haut une fois affichée à 1100 px


def test_ground_ortho_fill_is_neutral_without_blotches(hedge_scene) -> None:
    """Sous toits/houppiers : couleur de sol médiane locale (pas de bavure d'un liseré clair
    voisin par plus proche voisin), légère texture, pas de tache."""
    from dataclasses import replace

    from vueterrain.domain import GeoTransform, Raster
    from vueterrain.viewshed.view import ground_ortho

    grass = np.array([60, 140, 50])
    rng = np.random.default_rng(0)
    rgb = np.clip(grass + rng.normal(0, 6, (500, 500, 3)), 0, 255).astype(np.uint8)
    X, Y = np.meshgrid(-50 + 0.2 * (np.arange(500) + 0.5), 50 - 0.2 * (np.arange(500) + 0.5))
    hedge = (np.abs(X) <= 15) & (Y >= -11) & (Y <= -9)
    rgb[hedge] = (200, 30, 30)
    strip = (np.abs(X) <= 15) & (Y > -8.4) & (Y <= -7.6)  # liseré clair (gravier, mur)
    rgb[strip] = (240, 240, 235)
    sc = replace(hedge_scene, ortho=Raster(rgb, GeoTransform(-50.0, 50.0, 0.2)))
    g = ground_ortho(sc).data.astype(float)
    inner = (np.abs(X) <= 14) & (Y >= -11.4) & (Y <= -8.6)
    fill = g[inner]
    assert np.abs(fill.mean(axis=0) - grass).max() <= 12  # teinte du sol environnant
    assert np.abs(fill - grass).max() <= 45  # aucune tache claire (gravier propagé)
    lum = fill.mean(axis=1)
    assert 0.5 <= lum.std() <= 12  # texture légère, ni aplat ni bruit fort
    # le liseré clair bordant le toit (débord de toiture, mur, ombre) est aussi neutralisé
    assert np.abs(g[strip].mean(axis=0) - grass).max() <= 12
    assert np.abs(g[strip] - grass).max() <= 45
    out = ~((np.abs(X) <= 15.9) & (Y >= -11.9) & (Y <= -7.3))  # (+ frange d'un pixel)
    np.testing.assert_array_equal(g[out], rgb[out].astype(float))  # sol intact


def test_natural_style_near_ground_detail_texture() -> None:
    """Premier plan (vue humaine) : grain de sol ancré au monde, fondu avec la distance ;
    évite l'aplat flou d'une ortho à 20 cm vue à 2 m. Panorama d'analyse inchangé."""
    from vueterrain.domain import GeoTransform, Raster
    from vueterrain.viewshed.render import NATURAL_STYLE

    rgb = np.zeros((600, 600, 3), np.uint8)
    rgb[...] = (70, 120, 60)
    sc = synthetic.make_scene(
        synthetic.flat(Bbox.around(0.0, 0.0, 60.0), 0.5),
        ortho=Raster(rgb, GeoTransform(-60.0, 60.0, 0.2)),
    )
    spec = PanoramaSpec(0.1, 0.1, -20.0, 0.0, az_start_deg=150.0, az_span_deg=40.0)
    nat = RayMarchRenderer(style=NATURAL_STYLE)
    a = nat.render(sc, vp0(), spec)
    assert a.color is not None
    lum = a.color.astype(float).mean(axis=-1)
    el = spec.elevations()
    near = lum[(el < -12)]  # sol à ~2-5 m
    far = lum[(el > -1.45) & (el < -1.25)]  # sol à ~45-50 m
    assert near.std() > 2.0 and far.std() < 1.0
    # ancré au monde : même rendu sur un cadrage décalé (colonnes communes)
    spec2 = PanoramaSpec(0.1, 0.1, -20.0, 0.0, az_start_deg=160.0, az_span_deg=40.0)
    b = nat.render(sc, vp0(), spec2)
    assert b.color is not None
    np.testing.assert_array_equal(a.color[:, 100:], b.color[:, :300])
    plain = RayMarchRenderer().render(sc, vp0(), spec)
    assert plain.color is not None
    assert plain.color.astype(float).mean(axis=-1)[el < -12].std() < 1.0


def test_object_label_kept_inside_image_at_edges() -> None:
    """Libellé d'un cadre touchant le bord gauche ou droit : entièrement dans l'image."""
    from vueterrain.analysis.images import human_view_image
    from vueterrain.domain import PanoramaBuffers, PanoramaSpec

    spec = PanoramaSpec(0.1, 0.1, -10.0, 10.0, az_start_deg=100.0, az_span_deg=60.0)
    h, w = spec.height, spec.width
    buf = PanoramaBuffers(
        spec,
        np.full((h, w), np.inf, np.float32),
        np.zeros((h, w), np.int32),
        np.full((h, w, 3), 30, np.uint8),
    )

    def label_ink(c0: int, c1: int) -> int:
        img = np.asarray(human_view_image(buf, boxes=[("Abri de jardin", (c0, 60, c1, 150))]))
        top = img[:50]  # au-dessus du cadre : uniquement le libellé
        return int((top.min(-1) > 200).sum())  # pixels blancs du texte

    ref = label_ink(250, 300)
    assert ref > 0
    assert label_ink(0, 30) == ref
    assert label_ink(w - 30, w - 1) == ref
