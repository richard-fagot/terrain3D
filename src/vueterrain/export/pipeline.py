"""`export_all` : produit tous les fichiers d'un terrain texturé dans un dossier."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from vueterrain.domain import SceneObject, TerrainScene, Viewpoint
from vueterrain.export.geotiff import write_geotiff
from vueterrain.export.meshfiles import dump_json, write_glb, write_obj, write_ply
from vueterrain.export.metadata import (
    attributions,
    build_metadata,
    collect_provenance,
    gltf_extras,
)
from vueterrain.objects import object_mesh, place_on_terrain
from vueterrain.terrain import build_textured_terrain, vertical_error

ProgressCallback = Callable[[str, float], None]


def export_all(
    scene: TerrainScene,
    out_dir: str | Path,
    viewpoints: Sequence[Viewpoint] = (),
    objects: Sequence[SceneObject] = (),
    progress: ProgressCallback | None = None,
    *,
    near_radius: float = 60.0,
    max_error: float = 0.5,
    decimate: bool = True,
    texture_max_size: int = 8192,
    jpeg_quality: int = 90,
    with_ply: bool = False,
    full_resolution_xy: Sequence[tuple[float, float]] | None = None,
) -> dict[str, Path]:
    """Écrit dans `out_dir` : terrain.glb/.obj/.mtl/.jpg, mnt/mns/ortho.tif, metadata.json,
    import_blender.py (+ terrain.ply si `with_ply`, scene_objets.glb si `objects`).

    Retourne {nom de fichier: chemin}. Les points de vue sans `ground_z` sont posés sur le MNT,
    les objets sans `base_z` aussi (minimum du MNT sur l'emprise).
    `full_resolution_xy` : points de pleine résolution utilisés seulement si aucun point de vue
    n'est donné (le pipeline passe le centre de la bbox) ; consigné dans `mesh` (metadata.json).
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    files: dict[str, Path] = {}

    def step(name: str, frac: float) -> None:
        if progress:
            progress(name, frac)

    vps = [
        vp if vp.ground_z is not None else vp.with_ground(scene.ground_z(vp.x, vp.y))
        for vp in viewpoints
    ]
    objs = [place_on_terrain(o, scene.dtm) for o in objects]
    vp_xy = [(v.x, v.y) for v in vps]
    fallback_note: dict[str, Any] = {}
    if not vp_xy and full_resolution_xy:
        vp_xy = [(float(x), float(y)) for x, y in full_resolution_xy]
        fallback_note = {
            "full_resolution_points": "bbox_center (aucun point de vue)",
            "full_resolution_xy": [list(p) for p in vp_xy],
        }

    step("maillage", 0.0)
    tt = build_textured_terrain(
        scene,
        vp_xy,
        near_radius=near_radius,
        max_error=max_error,
        decimate=decimate,
        texture_max_size=texture_max_size,
        jpeg_quality=jpeg_quality,
        attribution=" | ".join(attributions(collect_provenance(scene))),
    )
    raster = scene.dsm
    err = vertical_error(tt.mesh, raster, vp_xy, near_radius)
    stats: dict[str, Any] = {
        **tt.mesh.stats,
        **err,
        "surface": "dsm",
        **fallback_note,
        "texture_size_px": list(tt.texture.size) if tt.texture else [],
    }
    if tt.texture:
        stats["texture_warnings"] = list(tt.texture.warnings)
    step("maillage", 0.4)

    extent = tt.mesh.extent.to_dict()
    names = [
        "terrain.glb", "terrain.obj", "terrain.mtl", "terrain.jpg", "mnt.tif", "mns.tif",
        "metadata.json", "import_blender.py",
    ]  # fmt: skip
    if scene.ortho is not None:
        names.append("ortho.tif")
    if with_ply:
        names.append("terrain.ply")
    if objs:
        names.append("scene_objets.glb")
    meta = build_metadata(scene, extent, vps, objs, stats, sorted(names))
    extras = gltf_extras(meta)

    files["terrain.glb"] = write_glb(tt, out / "terrain.glb", extras)
    step("GLB", 0.55)
    if objs:
        obj_meshes = [object_mesh(o, scene.frame) for o in objs]
        files["scene_objets.glb"] = write_glb(tt, out / "scene_objets.glb", extras, obj_meshes)
    header = (
        "VueTerrain – terrain.obj, Z haut, repère local (origine L93 dans metadata.json)\n"
        + "\n".join(meta["attributions"])
    )
    for p in write_obj(tt, out / "terrain.obj", header=header):
        files[p.name] = p
    if with_ply:
        files["terrain.ply"] = write_ply(tt, out / "terrain.ply", "\n".join(meta["attributions"]))
    step("OBJ", 0.7)

    files["mnt.tif"] = write_geotiff(scene.dtm, out / "mnt.tif", "MNT (sol nu), NGF-IGN69")
    files["mns.tif"] = write_geotiff(scene.dsm, out / "mns.tif", "MNS (sursol), NGF-IGN69")
    if scene.ortho is not None:
        files["ortho.tif"] = write_geotiff(scene.ortho, out / "ortho.tif", "Orthophotographie RGB")
    step("GeoTIFF", 0.85)

    script = out / "import_blender.py"
    shutil.copyfile(Path(__file__).with_name("blender_script.py"), script)
    files["import_blender.py"] = script
    files["metadata.json"] = dump_json(out / "metadata.json", meta)
    step("terminé", 1.0)
    return files


def export_files_summary(files: dict[str, Path]) -> dict[str, int]:
    """Taille en octets de chaque fichier exporté."""
    return {k: p.stat().st_size for k, p in files.items()}


__all__ = ["export_all", "export_files_summary"]
