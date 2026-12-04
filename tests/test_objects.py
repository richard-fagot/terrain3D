import numpy as np
import pytest
import trimesh

from tests.terrain_fixtures import make_scene
from vueterrain.domain import ObjectShape
from vueterrain.objects import (
    CATALOG,
    ground_base_z,
    import_mesh_object,
    make_object,
    object_mesh,
    place_on_terrain,
)
from vueterrain.terrain.query import heights_at


def test_catalog_shed_dimensions() -> None:
    o = make_object("abri_jardin", 550050.0, 6237750.0)
    assert (o.width, o.depth, o.height) == (3.0, 2.0, 2.3)
    assert o.shape is ObjectShape.BOX
    assert {"cabane", "poteau", "portique_jeux"} <= set(CATALOG)
    assert make_object("poteau", 0, 0).shape is ObjectShape.CYLINDER
    with pytest.raises(KeyError):
        make_object("inconnu", 0, 0)


def test_base_z_modes_on_slope() -> None:
    sc = make_scene(canopy=False)
    o = make_object("abri_jardin", 550050.0, 6237750.0, rotation_deg=30.0)
    zmin = ground_base_z(o, sc.dtm, "min")
    zmax = ground_base_z(o, sc.dtm, "max")
    zc = ground_base_z(o, sc.dtm, "center")
    assert zmin < zc < zmax
    assert abs(zc - float(sc.dtm.sample(o.x, o.y)[0])) < 1e-9
    assert place_on_terrain(o, sc.dtm).base_z == zmin
    assert place_on_terrain(make_object("poteau", 0, 0, base_z=5.0), sc.dtm).base_z == 5.0


def test_box_mesh_local_pose_and_rotation() -> None:
    sc = make_scene(canopy=False)
    o = place_on_terrain(make_object("abri_jardin", 550050.0, 6237750.0, rotation_deg=90.0), sc.dtm)
    m = object_mesh(o, sc.frame)
    lo, hi = m.bounds
    # rotation 90° horaire : la largeur 3 m (X) devient la direction nord-sud
    assert np.allclose(hi - lo, [2.0, 3.0, 2.3], atol=1e-6)
    cx = o.x - sc.frame.origin_x
    assert np.allclose((lo + hi)[:2] / 2, [cx, o.y - sc.frame.origin_y], atol=1e-6)
    assert abs(lo[2] - (o.base_z - sc.frame.origin_z)) < 1e-6
    assert m.is_watertight and m.volume > 0
    # coins du mesh = bounding_corners() du domaine
    corners = o.bounding_corners() - [sc.frame.origin_x, sc.frame.origin_y, sc.frame.origin_z]
    assert np.allclose(
        np.sort(corners, axis=0), np.sort(trimesh.bounds.corners(m.bounds), axis=0), atol=1e-6
    )


def test_cylinder_mesh() -> None:
    sc = make_scene(canopy=False)
    o = place_on_terrain(make_object("poteau", 550050.0, 6237750.0), sc.dtm)
    m = object_mesh(o, sc.frame)
    lo, hi = m.bounds
    assert abs((hi - lo)[2] - 6.0) < 1e-6 and abs((hi - lo)[0] - 0.2) < 1e-3


@pytest.mark.parametrize("ext", ["obj", "glb"])
def test_import_mesh_fits_bbox(tmp_path, ext) -> None:  # type: ignore[no-untyped-def]
    src = trimesh.creation.box(extents=(2.0, 1.0, 4.0))  # Z haut
    if ext == "glb":  # glTF = Y haut : (x, y, z) -> (x, z, -y)
        src.vertices = np.column_stack(
            [src.vertices[:, 0], src.vertices[:, 2], -src.vertices[:, 1]]
        )
    path = tmp_path / f"m.{ext}"
    src.export(path)
    o = import_mesh_object(path, "imp", 550050.0, 6237750.0, target_height=2.0)
    assert o.shape is ObjectShape.MESH
    assert (o.width, o.depth, o.height) == pytest.approx((1.0, 0.5, 2.0))
    sc = make_scene(canopy=False)
    o = place_on_terrain(o, sc.dtm)
    m = object_mesh(o, sc.frame)
    assert np.allclose(m.bounds[1] - m.bounds[0], [1.0, 0.5, 2.0], atol=1e-5)
    top = heights_at(m.vertices, m.faces, [[o.x - sc.frame.origin_x, o.y - sc.frame.origin_y]])
    assert abs(top[0] - (o.base_z - sc.frame.origin_z + 2.0)) < 1e-4


def _asymmetric_source() -> trimesh.Trimesh:
    """Z haut : boîte 2×1×1 + tour 0,2×0,2 de 3 m de haut au coin (+X, +Y)."""
    base = trimesh.creation.box(extents=(2.0, 1.0, 1.0))
    base.apply_translation([0, 0, 0.5])
    tower = trimesh.creation.box(extents=(0.2, 0.2, 3.0))
    tower.apply_translation([0.9, 0.4, 1.5])
    return trimesh.util.concatenate([base, tower])


@pytest.mark.parametrize("ext", ["obj", "glb"])
def test_import_keeps_handedness_and_asymmetry(tmp_path, ext) -> None:  # type: ignore[no-untyped-def]
    """La tour doit rester au coin (+est, +nord) : vérifie le signe de la conversion Y→Z haut."""
    src = _asymmetric_source()
    if ext == "glb":  # glTF = Y haut : (x, y, z) -> (x, z, -y)
        src.vertices = np.column_stack(
            [src.vertices[:, 0], src.vertices[:, 2], -src.vertices[:, 1]]
        )
    path = tmp_path / f"a.{ext}"
    src.export(path)
    o = import_mesh_object(path, "asym", 550050.0, 6237750.0)
    assert (o.width, o.depth, o.height) == pytest.approx((2.0, 1.0, 3.0), abs=1e-6)
    sc = make_scene(canopy=False)
    o = place_on_terrain(o, sc.dtm)
    m = object_mesh(o, sc.frame)
    top = m.vertices[np.argmax(m.vertices[:, 2])]
    cx, cy = o.x - sc.frame.origin_x, o.y - sc.frame.origin_y
    assert top[0] - cx > 0.5 and top[1] - cy > 0.2  # coin nord-est conservé
    # rotation 180° : la tour passe au sud-ouest
    m2 = object_mesh(
        place_on_terrain(
            import_mesh_object(path, "a2", 550050.0, 6237750.0, rotation_deg=180.0), sc.dtm
        ),
        sc.frame,
    )
    top2 = m2.vertices[np.argmax(m2.vertices[:, 2])]
    assert top2[0] - cx < -0.5 and top2[1] - cy < -0.2


def test_base_z_uses_dense_footprint_sampling() -> None:
    """Un pic étroit hors des diagonales abaisse/hausse bien le min/max sur l'emprise."""
    from vueterrain.domain import GeoTransform, Raster

    z = np.full((60, 60), 100.0, np.float32)
    z[24:31, 30:37] = 90.0  # creux de 3,5 m, décentré
    dtm = Raster(z, GeoTransform(550000.0, 6237760.0, 0.5))
    x, y = dtm.transform.rc_to_xy(27, 33)
    o = make_object("abri_jardin", float(x) + 0.7, float(y) - 0.3)
    assert ground_base_z(o, dtm, "min") == pytest.approx(90.0, abs=1e-3)
