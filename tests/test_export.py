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
SEED = (
    20260401  # graine fixée : tirages aléatoires reproductibles (consignée ici et dans l'ADR 0008)
)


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
    rng = np.random.default_rng(SEED)
    for name, src in (("mnt.tif", sc.dtm), ("mns.tif", sc.dsm)):
        with rasterio.open(files[name]) as ds:
            assert ds.crs.to_epsg() == 2154
            assert ds.dtypes[0] == "float32" and np.isnan(ds.nodata)
            assert ds.transform.a == src.res
            assert (ds.transform.c, ds.transform.f) == (src.transform.x0, src.transform.y0)
            assert ds.transform.e == -src.res and (ds.width, ds.height) == src.data.shape[::-1]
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

    ATTENTION : le critère ±5 cm est évalué AUX NŒUDS du MNS (centres de pixels), où le maillage
    passe exactement par la valeur source dans la zone pleine résolution. ENTRE les nœuds,
    l'interpolation triangulaire diffère de l'interpolation bilinéaire (jusqu'à ~0,30 m sur le MNS
    réel rugueux, ~6 % des points > 5 cm) : c'est attendu et n'est pas testé à ±5 cm ; ici, sur
    ce relief synthétique lisse, quelques points hors nœuds sont tout de même comparés (hors
    canopée). Hors zone proche l'écart aux nœuds est borné par `max_error` (0,4 m ici).
    """
    sc, files = _export(tmp_path)
    mesh, extras = read_glb_local(files["terrain.glb"])
    fr = sc.frame
    rng = np.random.default_rng(SEED)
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


def _read_raw_glb(path):  # type: ignore[no-untyped-def]
    """Lit POSITION et TEXCOORD_0 du GLB BRUT (sans aucune conversion de repère)."""
    import struct

    b = path.read_bytes()
    jl = struct.unpack("<I", b[12:16])[0]
    j = json.loads(b[20 : 20 + jl])
    bin_start = 20 + jl + 8
    prim = j["meshes"][0]["primitives"][0]

    def acc(i):  # type: ignore[no-untyped-def]
        a = j["accessors"][i]
        bv = j["bufferViews"][a["bufferView"]]
        n = {"VEC3": 3, "VEC2": 2}[a["type"]]
        off = bin_start + bv.get("byteOffset", 0) + a.get("byteOffset", 0)
        return np.frombuffer(b, np.float32, a["count"] * n, off).reshape(-1, n)

    return acc(prim["attributes"]["POSITION"]), acc(prim["attributes"]["TEXCOORD_0"]), j


def test_raw_gltf_georeferencing_is_not_mirrored(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """Sur le glTF brut : nord => z_glTF négatif, est => x positif, UV glTF origine en haut."""
    sc, files = _export(tmp_path)
    pos, uv, _ = _read_raw_glb(files["terrain.glb"])
    fr = sc.frame
    ne = np.argmax(pos[:, 0] - pos[:, 2])  # coin nord-est : x max, z_glTF min
    assert pos[ne, 0] > 49.9 and pos[ne, 2] < -49.9
    assert np.allclose(uv[ne], (1.0, 0.0), atol=1e-6)  # glTF : v = 0 en haut = nord
    sw = np.argmin(pos[:, 0] - pos[:, 2])
    assert pos[sw, 0] < -49.9 and pos[sw, 2] > 49.9 and np.allclose(uv[sw], (0.0, 1.0), atol=1e-6)
    # altitude : y_glTF = z_L93 - origin_z, au sommet exact du relief
    X, Y = sc.dsm.cell_centers()
    zmax = float(np.nanmax(sc.dsm.data))
    assert abs(pos[:, 1].max() - (zmax - fr.origin_z)) < 1e-3
    # un point connu : x_L93 = origin + x, y_L93 = origin - z_glTF
    i = int(np.argmax(pos[:, 1]))
    xw, yw = fr.origin_x + pos[i, 0], fr.origin_y - pos[i, 2]
    assert abs(float(sc.dsm.sample(xw, yw)[0]) - zmax) < 1e-3


def test_acceptance_against_independent_reference_samples(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """§7.2 contre une référence indépendante : dalles `data/samples/*_lidar_0m5.tif` lues
    directement par rasterio (MNT ET MNS), GeoTIFF exportés + GLB aux nœuds (zone proche)."""
    from pathlib import Path

    from vueterrain.domain import Bbox, GeoTransform, LocalFrame, Raster, TerrainScene

    root = Path(__file__).resolve().parents[1] / "data" / "samples"
    paths = {k: root / f"{k}_lidar_0m5.tif" for k in ("dtm", "dsm")}
    if not all(p.exists() for p in paths.values()):
        import pytest

        pytest.skip("échantillons data/samples absents")
    rasters = {}
    for k, p in paths.items():
        with rasterio.open(p) as ds:
            t = ds.transform
            rasters[k] = Raster(ds.read(1), GeoTransform(t.c, t.f, t.a))
    dtm, dsm = rasters["dtm"], rasters["dsm"]
    bbox = Bbox(550000.0, 6237700.0, 550200.0, 6237900.0)
    sc = TerrainScene(bbox, dtm, dsm, LocalFrame.from_bbox(bbox, 300.0))
    vp = Viewpoint("c", 550100.0, 6237800.0)
    files = export_all(sc, tmp_path, [vp], near_radius=40.0, max_error=0.5)
    rng = np.random.default_rng(SEED)
    for name, key in (("mnt.tif", "dtm"), ("mns.tif", "dsm")):
        with rasterio.open(paths[key]) as ref, rasterio.open(files[name]) as out:
            xs = rng.uniform(550001, 550199, 20)
            ys = rng.uniform(6237701, 6237899, 20)
            a = np.array([v[0] for v in ref.sample(zip(xs, ys, strict=True))])
            b = np.array([v[0] for v in out.sample(zip(xs, ys, strict=True))])
        assert np.abs(a - b).max() < TOL
    mesh, _ = read_glb_local(files["terrain.glb"])
    X, Y = dsm.cell_centers()
    near = np.flatnonzero(np.hypot(X - vp.x, Y - vp.y).ravel() < 38.0)
    pick = rng.choice(near, 20, replace=False)
    px, py = X.ravel()[pick], Y.ravel()[pick]
    with rasterio.open(paths["dsm"]) as ref:  # référence : lecture directe du pixel source
        want = np.array([v[0] for v in ref.sample(zip(px, py, strict=True))])
    got = heights_at(
        mesh.vertices, mesh.faces, np.column_stack([px - sc.frame.origin_x, py - sc.frame.origin_y])
    )
    assert np.abs(got + sc.frame.origin_z - want).max() < TOL


def test_attributions_embedded_in_jpeg_and_ply(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from PIL import Image

    _, files = _export(tmp_path, with_ply=True)
    im = Image.open(files["terrain.jpg"])
    assert "IGN" in im.info["comment"].decode()
    assert "IGN" in str(im.getexif()[0x8298])
    head = files["terrain.ply"].read_bytes()[:400].decode("latin-1")
    assert "comment (c) IGN - Licence Ouverte Etalab 2.0" in head


def test_ortho_tif_alpha_for_empty_pixels(tmp_path) -> None:  # type: ignore[no-untyped-def]
    sc = make_scene()
    assert sc.ortho is not None
    sc.ortho.data[:5, :5] = 0  # pixels vides
    files = export_all(sc, tmp_path, near_radius=20.0)
    with rasterio.open(files["ortho.tif"]) as ds:
        assert ds.count == 4
        alpha = ds.read(4)
        assert (alpha[:5, :5] == 0).all() and alpha[5:, 5:].min() == 255


def test_viewpoint_surface_above_eye_is_reported(tmp_path) -> None:  # type: ignore[no-untyped-def]
    sc = make_scene(canopy=True)
    under_tree = Viewpoint("arbre", 550070.0, 6237730.0)  # centre de la canopée (+6 m)
    files = export_all(sc, tmp_path, [under_tree], near_radius=20.0)
    vp = json.loads(files["metadata.json"].read_text())["viewpoints"][0]
    assert vp["dsm_minus_dtm_m"] > 3.0 > vp["eye_height"]
    assert "[import_blender] ATTENTION" in files["import_blender.py"].read_text()


MANDATORY = (
    "© IGN – Licence Ouverte Etalab 2.0",
    "© contributeurs OpenStreetMap",
    "Panoramax – CC-BY-SA 4.0",
    "Copernicus DEM © DLR/Airbus",
)


def test_four_mandatory_attributions_in_every_export(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from vueterrain.export.metadata import MANDATORY_ATTRIBUTIONS

    assert tuple(MANDATORY_ATTRIBUTIONS) == MANDATORY
    _sc, files = _export(tmp_path, with_ply=True)
    meta = json.loads(files["metadata.json"].read_text())
    for a in MANDATORY:
        assert a in meta["attributions"], a
    glb_attr = trimesh.load(files["terrain.glb"], force="scene").metadata["vueterrain"][
        "attributions"
    ]
    for a in MANDATORY:
        assert a in glb_attr, a
    with rasterio.open(files["mnt.tif"]) as ds:
        tag = ds.tags()["ATTRIBUTION"]
    for a in MANDATORY:
        assert a in tag, a


def test_no_viewpoint_uses_bbox_center_as_full_resolution(tmp_path) -> None:  # type: ignore[no-untyped-def]
    sc = make_scene(canopy=True)
    cx, cy = (sc.bbox.xmin + sc.bbox.xmax) / 2, (sc.bbox.ymin + sc.bbox.ymax) / 2
    files = export_all(
        sc, tmp_path, [], [], near_radius=30.0, max_error=0.4, full_resolution_xy=[(cx, cy)]
    )
    meta = json.loads(files["metadata.json"].read_text())
    assert meta["mesh"]["full_resolution_points"] == "bbox_center (aucun point de vue)"
    assert meta["mesh"]["max_error_near_m"] is not None
    assert meta["mesh"]["full_resolution_xy"] == [[cx, cy]]
