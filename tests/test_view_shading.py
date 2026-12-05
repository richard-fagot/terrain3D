"""Habillage des vues humaines : ortho de l'anneau intermédiaire (ADR 0012) et ombrage des
objets (soleil, ambiance, contour). Terrain synthétique uniquement."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from tests import synthetic
from vueterrain.domain import (
    Bbox,
    GeoTransform,
    ObjectShape,
    PanoramaSpec,
    Raster,
    SceneObject,
    SurfaceClass,
    TerrainScene,
    Viewpoint,
)
from vueterrain.viewshed import RayMarchRenderer
from vueterrain.viewshed.render import NATURAL_STYLE, PANORAMA_STYLE, light_vector

EYE = 1.1
GRAY = (128, 128, 128)
RED = (200, 40, 40)
BLUE = (40, 60, 200)
# Sans brume ni ombrage variable (plan) : seules les couleurs d'ortho comptent
NO_HAZE = replace(NATURAL_STYLE, haze_max=0.0)


def vp0() -> Viewpoint:
    return Viewpoint("P", 0.0, 0.0, eye_height=EYE, ground_z=0.0)


def rgb_raster(bbox: Bbox, res: float, fn) -> Raster:  # type: ignore[no-untyped-def]
    """Ortho RGB uint8 : fn(X, Y) -> (rows, cols, 3)."""
    cols, rows = int(round(bbox.width / res)), int(round(bbox.height / res))
    r = Raster(np.zeros((rows, cols, 3), np.uint8), GeoTransform(bbox.xmin, bbox.ymax, res))
    X, Y = r.cell_centers()
    r.data[:] = fn(X, Y)
    return r


def uniform(color: tuple[int, int, int]):  # type: ignore[no-untyped-def]
    return lambda X, Y: np.broadcast_to(np.array(color, np.uint8), (*X.shape, 3))


def east_red_west_blue(X, Y):  # type: ignore[no-untyped-def]
    return np.where((X > 0)[..., None], np.array(RED, np.uint8), np.array(BLUE, np.uint8))


@pytest.fixture(scope="module")
def ring_scene() -> TerrainScene:
    """Zone plane ±100 m (ortho grise 0,5 m), anneau plan 5 m sur ±1000 m, ortho d'anneau
    2 m sur ±600 m : est rouge, ouest bleu."""
    zone = Bbox.around(0.0, 0.0, 100.0)
    s = synthetic.make_scene(synthetic.flat(zone, 0.5), ortho=rgb_raster(zone, 0.5, uniform(GRAY)))
    mid = synthetic.flat(Bbox.around(0.0, 0.0, 1000.0), 5.0)
    mid_ortho = rgb_raster(Bbox.around(0.0, 0.0, 600.0), 2.0, east_red_west_blue)
    return replace(s, mid_dems=(mid,), mid_ortho=mid_ortho)


def row_for_distance(spec: PanoramaSpec, d: float) -> int:
    """Ligne dont le rayon touche le plan z = 0 à la distance horizontale `d`."""
    el = -np.degrees(np.arctan(EYE / d))
    return int(np.argmin(np.abs(spec.elevations() - el)))


SPEC = PanoramaSpec(az_res_deg=0.5, el_res_deg=0.02, el_min_deg=-3.0, el_max_deg=1.0)


def col_for(spec: PanoramaSpec, az: float) -> int:
    return int(np.argmin(np.abs(spec.azimuths() - az)))


# ----------------------------------------------------------------------- ortho de l'anneau
def test_mid_ortho_colors_ring_hits(ring_scene: TerrainScene) -> None:
    r = RayMarchRenderer(style=NO_HAZE)
    buf = r.render(ring_scene, vp0(), SPEC)
    assert buf.color is not None
    row = row_for_distance(SPEC, 350.0)
    east, west = buf.color[row, col_for(SPEC, 90.0)], buf.color[row, col_for(SPEC, 270.0)]
    assert buf.ids[row, col_for(SPEC, 90.0)] == SurfaceClass.FAR_HORIZON
    assert east[0] > 1.5 * east[2] and east[0] > 120  # rouge
    assert west[2] > 1.5 * west[0] and west[2] > 120  # bleu
    # sans ortho d'anneau : teinte uniforme, identique est/ouest
    plain = r.render(replace(ring_scene, mid_ortho=None), vp0(), SPEC)
    assert plain.color is not None
    pe, pw = plain.color[row, col_for(SPEC, 90.0)], plain.color[row, col_for(SPEC, 270.0)]
    np.testing.assert_array_equal(pe, pw)


def test_mid_ortho_outside_extent_or_nan_keeps_previous_tint(ring_scene: TerrainScene) -> None:
    r = RayMarchRenderer(style=NO_HAZE)
    buf = r.render(ring_scene, vp0(), SPEC)
    plain = r.render(replace(ring_scene, mid_ortho=None), vp0(), SPEC)
    assert buf.color is not None and plain.color is not None
    row = row_for_distance(SPEC, 850.0)  # hors de l'emprise de l'ortho d'anneau (600 m)
    np.testing.assert_array_equal(buf.color[row], plain.color[row])
    # ortho flottante avec NaN : traitée comme hors emprise
    mo = ring_scene.mid_ortho
    assert mo is not None
    data = mo.data.astype(np.float32)
    data[...] = np.nan
    nan_scene = replace(ring_scene, mid_ortho=Raster(data, mo.transform, mo.crs))
    nb = r.render(nan_scene, vp0(), SPEC)
    assert nb.color is not None
    np.testing.assert_array_equal(nb.color, plain.color)


def test_mid_ortho_transition_is_smooth(ring_scene: TerrainScene) -> None:
    """Le long d'une colonne (est), pas de saut franc de couleur au bord de la zone."""
    spec = PanoramaSpec(az_res_deg=0.5, el_res_deg=0.005, el_min_deg=-1.5, el_max_deg=-0.2)
    r = RayMarchRenderer(style=NO_HAZE)
    buf = r.render(ring_scene, vp0(), spec)
    assert buf.color is not None
    c = col_for(spec, 90.0)
    near, far = row_for_distance(spec, 60.0), row_for_distance(spec, 200.0)
    col = buf.color[far : near + 1, c].astype(np.float64)
    contrast = float(np.abs(col[0] - col[-1]).max())
    assert contrast > 50  # gris -> rouge
    steps = np.abs(np.diff(col, axis=0)).max(axis=1)
    assert steps.max() < 0.35 * contrast


def test_ids_and_depth_unchanged_by_mid_ortho(ring_scene: TerrainScene) -> None:
    r = RayMarchRenderer(style=NATURAL_STYLE)
    a = r.render(ring_scene, vp0(), SPEC)
    b = r.render(replace(ring_scene, mid_ortho=None), vp0(), SPEC)
    np.testing.assert_array_equal(a.ids, b.ids)
    np.testing.assert_array_equal(a.depth, b.depth)


# ----------------------------------------------------------------------- ombrage des objets
def shelter(rot: float = 45.0, shape: ObjectShape = ObjectShape.BOX) -> SceneObject:
    return SceneObject(
        "abri",
        shape,
        x=0.0,
        y=-20.0,
        width=3.0,
        depth=3.0,
        height=2.5,
        radius=1.5,
        rotation_deg=rot,
        base_z=0.0,
        color="#8B5A2B",
    )


VIEW = PanoramaSpec(
    az_res_deg=0.05, el_res_deg=0.05, el_min_deg=-6.0, el_max_deg=6.0,
    az_start_deg=165.0, az_span_deg=30.0,
)  # fmt: skip


@pytest.fixture(scope="module")
def flat100() -> TerrainScene:
    return synthetic.flat_scene(100.0, 0.5)


def test_natural_style_sun_matches_blender_export() -> None:
    assert (NATURAL_STYLE.sun_az_deg, NATURAL_STYLE.sun_alt_deg) == (200.0, 45.0)
    r = RayMarchRenderer(style=NATURAL_STYLE)
    np.testing.assert_allclose(r.light, light_vector(200.0, 45.0))
    # l'argument explicite reste prioritaire, et le panorama garde sa lumière cartographique
    assert np.allclose(RayMarchRenderer(light_az_deg=10.0).light, light_vector(10.0, 45.0))
    assert np.allclose(RayMarchRenderer(style=PANORAMA_STYLE).light, light_vector(315.0, 45.0))


def object_lum(buf, az_lo: float, az_hi: float) -> float:  # type: ignore[no-untyped-def]
    """Luminance médiane des pixels intérieurs (hors contour) de l'objet dans [az_lo, az_hi]."""
    assert buf.color is not None
    obj = buf.ids == SurfaceClass.OBJECT_BASE
    pad = np.pad(obj, 2, constant_values=False)
    inner = obj.copy()
    for dr, dc in ((-2, 0), (2, 0), (0, -2), (0, 2)):
        inner &= pad[2 + dr : 2 + dr + obj.shape[0], 2 + dc : 2 + dc + obj.shape[1]]
    az = np.mod(buf.spec.azimuths() - az_lo, 360.0)[None, :].repeat(obj.shape[0], 0)
    sel = inner & (az <= np.mod(az_hi - az_lo, 360.0))
    assert sel.sum() > 20
    return float(np.median(buf.color.astype(np.float64).mean(axis=2)[sel]))


BASE_LUM = float(np.mean([0x8B, 0x5A, 0x2B]))


def test_object_faces_shaded_by_sun(flat100: TerrainScene) -> None:
    """Boîte tournée de 45° vue du sud (soleil à 200°) : faces sud-ouest (face au soleil) et
    sud-est visibles, nettement distinguées ; la face au soleil est la plus claire."""
    spec = replace(VIEW, az_start_deg=345.0)
    obj = replace(shelter(45.0), y=20.0)
    buf = RayMarchRenderer(style=NATURAL_STYLE).render(flat100, vp0(), spec, [obj])
    sw = object_lum(buf, 346.0, 359.5)  # à gauche (az < 0) : face sud-ouest
    se = object_lum(buf, 0.5, 14.0)
    assert sw > se + 10.0, (sw, se)
    assert sw < 1.3 * BASE_LUM


def test_object_shadowed_face_stays_readable(flat100: TerrainScene) -> None:
    """Contre-jour (vu du nord, soleil au sud) : faces à l'ombre lisibles (lumière ambiante)."""
    buf = RayMarchRenderer(style=NATURAL_STYLE).render(flat100, vp0(), VIEW, [shelter(45.0)])
    for lo, hi in ((166.0, 179.5), (180.5, 194.0)):
        assert object_lum(buf, lo, hi) > 0.4 * BASE_LUM


def test_object_outline_darker_than_face(flat100: TerrainScene) -> None:
    r = RayMarchRenderer(style=NATURAL_STYLE)
    buf = r.render(flat100, vp0(), VIEW, [shelter(0.0)])
    assert buf.color is not None
    obj = buf.ids == SurfaceClass.OBJECT_BASE
    lum = buf.color.astype(np.float64).mean(axis=2)
    pad = np.pad(obj, 1, constant_values=False)
    inner = obj & pad[:-2, 1:-1] & pad[2:, 1:-1] & pad[1:-1, :-2] & pad[1:-1, 2:]
    edge = obj & ~inner
    assert edge.any() and inner.any()
    assert float(np.median(lum[edge])) < 0.92 * float(np.median(lum[inner]))


@pytest.mark.parametrize("shape", [ObjectShape.BOX, ObjectShape.CYLINDER])
@pytest.mark.parametrize("style", [NATURAL_STYLE, PANORAMA_STYLE])
def test_object_shading_does_not_change_ids_or_depth(
    flat100: TerrainScene, shape: ObjectShape, style
) -> None:  # type: ignore[no-untyped-def]
    objs = [shelter(30.0, shape)]
    r = RayMarchRenderer(style=style)
    colored = r.render(flat100, vp0(), VIEW, objs)
    bare = RayMarchRenderer().render(flat100, vp0(), VIEW, objs, with_color=False)
    np.testing.assert_array_equal(colored.ids, bare.ids)
    np.testing.assert_array_equal(colored.depth, bare.depth)
    assert (colored.ids == SurfaceClass.OBJECT_BASE).sum() > 100


def test_cylinder_side_shading_varies_smoothly(flat100: TerrainScene) -> None:
    r = RayMarchRenderer(style=NATURAL_STYLE)
    buf = r.render(flat100, vp0(), VIEW, [shelter(0.0, ObjectShape.CYLINDER)])
    assert buf.color is not None
    obj = buf.ids == SurfaceClass.OBJECT_BASE
    row = int(np.nonzero(obj.any(axis=1))[0].mean())
    cols = np.nonzero(obj[row])[0][2:-2]  # hors contour
    lum = buf.color[row, cols].astype(np.float64).mean(axis=1)
    assert lum.max() - lum.min() > 5.0  # flanc modelé
    assert np.abs(np.diff(lum)).max() < 10.0  # sans arête
