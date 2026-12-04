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
