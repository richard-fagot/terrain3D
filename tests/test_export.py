import json

import numpy as np
import rasterio
import trimesh

from tests.terrain_fixtures import make_scene, terrain_fn
from vueterrain.domain import Sector, Viewpoint
from vueterrain.export import export_all
from vueterrain.export.meshfiles import read_glb_local
from vueterrain.objects import make_object
from vueterrain.terrain.query import heights_at

VP = Viewpoint("pv1", 550050.0, 6237750.0, sectors=(Sector(150.0, 240.0),), label="terrasse")
TOL = 0.05  # SPEC §7.2 : ±5 cm


def _export(tmp_path, **kw):  # type: ignore[no-untyped-def]
    sc = make_scene(canopy=True)
    shed = make_object("abri_jardin", 550030.0, 6237740.0)
    files = export_all(sc, tmp_path, [VP], [shed], near_radius=30.0, max_error=0.4, **kw)
    return sc, files


def test_export_all_files(tmp_path) -> None:  # type: ignore[no-untyped-def]
    sc, files = _export(tmp_path, with_ply=True)
    expected = {"terrain.glb", "terrain.obj", "terrain.mtl", "terrain.jpg", "terrain.ply",
                "mnt.tif", "mns.tif", "ortho.tif", "metadata.json", "import_blender.py",
                "scene_objets.glb"}  # fmt: skip
    assert expected <= set(files)
    assert all(p.exists() and p.stat().st_size > 0 for p in files.values())
    meta = json.loads(files["metadata.json"].read_text())
    assert meta["frame"]["origin_x"] == sc.frame.origin_x
    assert meta["viewpoints"][0]["default_azimuth_deg"] == 195.0
    assert any("IGN" in a for a in meta["attributions"])
    assert meta["mesh"]["max_error_near_m"] < 1e-3
    vp = meta["viewpoints"][0]
    assert abs(vp["x_local"] - (VP.x - sc.frame.origin_x)) < 1e-9
    assert abs(vp["eye_z"] - vp["ground_z"] - 1.10) < 1e-9
    ply = trimesh.load(files["terrain.ply"])
    assert ply.visual.kind == "vertex"


def test_acceptance_geotiff_altitudes_within_5cm(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """SPEC §7.2 : 20 points tirés au hasard, GeoTIFF exporté vs source (MNT et MNS)."""
    sc, files = _export(tmp_path)
    rng = np.random.default_rng()
    for name, src in (("mnt.tif", sc.dtm), ("mns.tif", sc.dsm)):
        with rasterio.open(files[name]) as ds:
            assert ds.crs.to_epsg() == 2154
            assert ds.dtypes[0] == "float32" and np.isnan(ds.nodata)
            assert ds.transform.a == src.res
            assert ds.tags()["LICENSE"].startswith("Licence Ouverte")
            assert "IGN" in ds.tags()["ATTRIBUTION"]
            xs = rng.uniform(src.bbox.xmin + 1, src.bbox.xmax - 1, 20)
            ys = rng.uniform(src.bbox.ymin + 1, src.bbox.ymax - 1, 20)
            got = np.array([v[0] for v in ds.sample(zip(xs, ys, strict=True))])
        # source de référence : pixel contenant le point (pas d'interpolation)
        r, c = src.transform.xy_to_rc(xs, ys)
        want = src.data[np.round(r).astype(int), np.round(c).astype(int)]
        assert np.abs(got - want).max() < TOL
    with rasterio.open(files["ortho.tif"]) as ds:
        assert ds.count == 3 and ds.dtypes[0] == "uint8"


def test_acceptance_glb_mesh_altitudes_within_5cm(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """SPEC §7.2 sur le GLB relu : rayons verticaux sur 20 points aléatoires.

    Zone pleine résolution : points quelconques (le maillage = triangulation exacte aux nœuds ;
    écart max à l'interpolation bilinéaire < 5 cm sur ce relief). Hors zone proche : écart borné
    par `max_error` (0,4 m ici), vérifié séparément.
    """
    sc, files = _export(tmp_path)
    mesh, extras = read_glb_local(files["terrain.glb"])
    fr = sc.frame
    rng = np.random.default_rng()
    ang = rng.uniform(0, 2 * np.pi, 20)
    rad = 30.0 * np.sqrt(rng.uniform(0, 1, 20))
    xs, ys = VP.x + rad * np.cos(ang), VP.y + rad * np.sin(ang)
    z_mesh = heights_at(
        mesh.vertices, mesh.faces, np.column_stack([xs - fr.origin_x, ys - fr.origin_y])
    )
    assert not np.isnan(z_mesh).any()
    z_world = z_mesh + fr.origin_z
    z_src = sc.dsm.sample(xs, ys)
    # le canopée bruitée est à ±0,1 m par pixel : on compare au MNS bilinéaire hors canopée
    clear = np.hypot(xs - 550070.0, ys - 6237730.0) > 10.0
    assert clear.any()
    assert np.abs(z_world - z_src)[clear].max() < TOL
    # aux nœuds du MNS (y compris sous canopée) : égalité stricte
    X, Y = sc.dsm.cell_centers()
    near = np.flatnonzero(np.hypot(X - VP.x, Y - VP.y).ravel() < 28.0)
    pick = rng.choice(near, 20, replace=False)
    zn = heights_at(
        mesh.vertices,
        mesh.faces,
        np.column_stack([X.ravel()[pick] - fr.origin_x, Y.ravel()[pick] - fr.origin_y]),
    )
    assert np.abs(zn + fr.origin_z - sc.dsm.data.ravel()[pick]).max() < TOL
    # hors zone proche : tolérance = max_error
    far = np.flatnonzero(np.hypot(X - VP.x, Y - VP.y).ravel() > 50.0)
    pick = rng.choice(far, 20, replace=False)
    zf = heights_at(
        mesh.vertices,
        mesh.faces,
        np.column_stack([X.ravel()[pick] - fr.origin_x, Y.ravel()[pick] - fr.origin_y]),
    )
    assert np.abs(zf + fr.origin_z - sc.dsm.data.ravel()[pick]).max() < 0.4 + 0.01
    # sanity du terrain analytique (sol nu)
    assert abs(terrain_fn(np.array([550000.0]), np.array([6237700.0]))[0] - 300.0) < 1e-9


def test_glb_roundtrip_texture_and_extras(tmp_path) -> None:  # type: ignore[no-untyped-def]
    sc, files = _export(tmp_path)
    scene = trimesh.load(files["terrain.glb"], force="scene")
    geom = scene.geometry["terrain"]
    assert geom.visual.kind == "texture"
    assert geom.visual.material.baseColorTexture is not None
    assert geom.visual.material.baseColorTexture.format == "JPEG"
    uv = np.asarray(geom.visual.uv)
    assert uv.min() >= 0 and uv.max() <= 1
    ex = scene.metadata["vueterrain"]
    assert ex["crs"] == "EPSG:2154"
    assert ex["origin_l93"]["x"] == sc.frame.origin_x
    assert ex["origin_l93"]["z"] == sc.frame.origin_z
    assert ex["bbox"]["xmin"] == sc.bbox.xmin
    assert any("Etalab" in a for a in ex["attributions"])
    # glTF = Y haut : y_gltf = altitude locale
    v = np.asarray(geom.vertices)
    assert v[:, 1].min() >= -1e-3 and abs(v[:, 0].min() + 50.0) < 0.01
    objs = trimesh.load(files["scene_objets.glb"], force="scene")
    assert set(objs.geometry) == {"terrain", "abri_jardin"}


def test_obj_roundtrip(tmp_path) -> None:  # type: ignore[no-untyped-def]
    sc, files = _export(tmp_path)
    assert files["terrain.obj"].read_text().startswith("# VueTerrain")
    assert "map_Kd terrain.jpg" in files["terrain.mtl"].read_text()
    m = trimesh.load(files["terrain.obj"], process=False)
    assert m.visual.kind == "texture" and m.visual.material.image is not None
    tt_faces = len(m.faces)
    glb, _ = read_glb_local(files["terrain.glb"])
    assert tt_faces == len(glb.faces)
    # OBJ en Z haut : mêmes altitudes que le GLB relu en repère local
    assert abs(m.vertices[:, 2].max() - glb.vertices[:, 2].max()) < 1e-3
    assert abs(m.bounds[0][0] + 50.0) < 0.01


def test_blender_script_is_standalone(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import ast

    _, files = _export(tmp_path)
    src = files["import_blender.py"].read_text()
    tree = ast.parse(src)  # syntaxe valide
    mods = {n.names[0].name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)}
    mods |= {
        n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module
    }
    assert not any(m.startswith("vueterrain") for m in mods)
    assert {"bpy", "mathutils"} <= mods


def test_glb_embeds_jpeg_bytes_unchanged(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Le JPEG q=90 est embarqué tel quel (pas de ré-encodage)."""
    _, files = _export(tmp_path)
    assert files["terrain.jpg"].read_bytes() in files["terrain.glb"].read_bytes()
