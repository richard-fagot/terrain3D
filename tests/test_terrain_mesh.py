import numpy as np
import pytest
import trimesh

from tests.terrain_fixtures import make_scene
from vueterrain.terrain import build_terrain_mesh, build_textured_terrain, vertical_error
from vueterrain.terrain.query import heights_at

VP = (550050.0, 6237750.0)


def test_full_mesh_topology_and_local_coords() -> None:
    sc = make_scene(canopy=False)
    m = build_terrain_mesh(sc.dtm, sc.frame, decimate=False)
    n = sc.dtm.shape[0]
    assert m.n_vertices == n * n
    assert m.n_faces == 2 * (n - 1) ** 2
    assert m.vertices.dtype == np.float32
    # coordonnées locales : centrées sur la bbox, Z relatif à origin_z
    assert abs(m.vertices[:, 0].min() + 50.0) < 0.01 and abs(m.vertices[:, 0].max() - 50.0) < 0.01
    assert m.vertices[:, 2].min() >= -1e-3
    tm = trimesh.Trimesh(m.vertices, m.faces, process=False)
    assert tm.is_winding_consistent
    assert (tm.face_normals[:, 2] > 0).all()  # toutes les faces vers le haut
    # emprise du maillage = bbox.snap (centres de pixels), pas le raster complet
    snap = sc.bbox.snap(0.5)
    assert (m.extent.xmin, m.extent.ymax) == (snap.xmin, snap.ymax)
    assert (m.extent.xmax, m.extent.ymin) == (snap.xmax, snap.ymin)


def test_nan_cells_are_skipped() -> None:
    sc = make_scene(hole=True, canopy=False)
    for dec in (False, True):
        m = build_terrain_mesh(sc.dtm, sc.frame, [VP], near_radius=200.0, decimate=dec)
        assert np.isfinite(m.vertices).all()
        tm = trimesh.Trimesh(m.vertices, m.faces, process=False)
        # centre du trou (lignes 40-60, colonnes 80-100) : aucun triangle ne le recouvre
        x = sc.dtm.transform.x0 + 90.0 * 0.5 - sc.frame.origin_x
        y = sc.dtm.transform.y0 - 50.0 * 0.5 - sc.frame.origin_y
        assert np.isnan(heights_at(tm.vertices, tm.faces, [[x, y]])[0])
    full = build_terrain_mesh(make_scene(canopy=False).dtm, sc.frame, decimate=False)
    assert m.n_faces < full.n_faces


def test_adaptive_decimation_respects_near_zone() -> None:
    sc = make_scene(canopy=False)
    r = 25.0
    full = build_terrain_mesh(sc.dsm, sc.frame, decimate=False)
    m = build_terrain_mesh(sc.dsm, sc.frame, [VP], near_radius=r, max_error=0.1)
    assert m.n_faces < 0.5 * full.n_faces
    # pleine résolution : tous les nœuds du disque proche sont des sommets
    X, Y = sc.dsm.cell_centers()
    near = np.hypot(X - VP[0], Y - VP[1]) <= r
    have = {
        (round(a, 2), round(b, 2))
        for a, b in (m.vertices[:, :2] + [sc.frame.origin_x, sc.frame.origin_y]).tolist()
    }
    pts = np.column_stack([X[near], Y[near]])
    assert all((round(a, 2), round(b, 2)) in have for a, b in pts.tolist())
    # erreur : nulle près du point de vue, bornée par max_error au loin
    err = vertical_error(m, sc.dsm, [VP], r)
    assert err["max_error_near_m"] < 1e-3
    assert err["max_error_m"] <= 0.1 + 1e-3
    # plus grossier au loin : les arêtes loin du point de vue sont plus longues
    tm = trimesh.Trimesh(m.vertices, m.faces, process=False)
    c = tm.triangles_center[:, :2] + [sc.frame.origin_x, sc.frame.origin_y]
    d = np.hypot(c[:, 0] - VP[0], c[:, 1] - VP[1])
    area = tm.area_faces
    assert area[d > 60].mean() > 4 * area[d < r].mean()


def test_decimated_mesh_is_watertight_surface_without_cracks() -> None:
    sc = make_scene()
    m = build_terrain_mesh(sc.dsm, sc.frame, [VP], near_radius=15.0, max_error=0.3)
    tm = trimesh.Trimesh(m.vertices, m.faces, process=False)
    assert tm.is_winding_consistent
    # arêtes de bord = périmètre du rectangle uniquement (aucune fissure interne)
    edges = tm.edges_sorted
    uniq, counts = np.unique(edges, axis=0, return_counts=True)
    border = uniq[counts == 1]
    v = tm.vertices[border.ravel()]
    on_border = (np.abs(np.abs(v[:, 0]) - 50) < 0.01) | (np.abs(np.abs(v[:, 1]) - 50) < 0.01)
    assert on_border.all()
    assert (counts <= 2).all()


def test_uv_in_unit_square_and_texture_exact_extent() -> None:
    sc = make_scene()
    tt = build_textured_terrain(sc, [VP], near_radius=10.0, texture_max_size=256)
    uv = tt.trimesh.visual.uv
    assert uv.min() >= 0.0 and uv.max() <= 1.0
    assert uv[:, 0].min() == 0.0 and uv[:, 0].max() == 1.0
    assert tt.texture is not None and max(tt.texture.size) == 256
    assert tt.texture.extent == sc.bbox.snap(0.5)  # ortho sur snap, pas sur le raster débordant
    assert tt.texture.image.format == "JPEG"
    # un sommet d'angle (xmin, ymax) a pour UV (0, 1)
    v = tt.trimesh.vertices
    i = int(np.argmin(v[:, 0] - v[:, 1]))
    assert tuple(uv[i]) == (0.0, 1.0)


def test_no_ortho_gives_untextured_mesh() -> None:
    sc = make_scene(ortho=False)
    tt = build_textured_terrain(sc, [VP], near_radius=10.0)
    assert tt.texture is None and tt.mesh.n_faces > 0


def test_small_raster_rejected() -> None:
    sc = make_scene()
    sc.dtm.data[:] = np.nan
    with pytest.raises(ValueError):
        build_terrain_mesh(sc.dtm, sc.frame, decimate=False)
