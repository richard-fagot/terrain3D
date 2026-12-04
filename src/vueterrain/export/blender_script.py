"""Import VueTerrain dans Blender (script AUTONOME : aucune dépendance au projet).

Usage (le dossier contient terrain.glb et metadata.json) :

    blender --python import_blender.py -- <dossier> [options]
    blender -b --python import_blender.py -- <dossier> --render

Options (après `--`) :
    --render            rend, pour chaque point de vue, une vue perspective et un panorama
                        équirectangulaire 360° (Cycles CPU) dans <dossier>/renders/
    --samples N         échantillons Cycles (défaut 24)
    --width W           largeur du rendu perspective (défaut 1280)
    --pano-width W      largeur du panorama (défaut 4096)
    --viewpoint ID      ne traiter que ce point de vue
    --with-objects      importer scene_objets.glb (terrain + objets) au lieu de terrain.glb
    --save FICHIER      enregistre un .blend
    --azimuth DEG       force l'azimut de visée (sinon : milieu du secteur d'intérêt, sinon sud)

Repère : le GLB est en Y haut (norme glTF) ; l'import Blender le convertit en Z haut :
X = est, Y = nord, Z = altitude - origin_z (voir metadata.json -> frame). Les caméras sont placées
en coordonnées locales à la hauteur d'œil. Colonne 0 du panorama = nord (convention VueTerrain).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import sys
from pathlib import Path
from typing import Any

import bpy
from mathutils import Vector

SUN_AZ = 200.0  # azimut du soleil (° horaire depuis le nord) : le ciel et la lampe concordent
SUN_ELEV = 45.0


def parse_args() -> argparse.Namespace:
    """Lit les options après `--` (dossier, rendu, échantillons, point de vue…)."""
    argv = sys.argv
    args = argv[argv.index("--") + 1 :] if "--" in argv else []
    p = argparse.ArgumentParser(prog="import_blender.py")
    p.add_argument("folder", nargs="?", default=str(Path(__file__).resolve().parent))
    p.add_argument("--render", action="store_true")
    p.add_argument("--samples", type=int, default=24)
    p.add_argument("--width", type=int, default=1280)
    p.add_argument("--pano-width", type=int, default=4096)
    p.add_argument("--viewpoint", default=None)
    p.add_argument("--with-objects", action="store_true")
    p.add_argument("--save", default=None)
    p.add_argument("--azimuth", type=float, default=None)
    return p.parse_args(args)


def sun_rotation(az_deg: float, elev_deg: float) -> Any:
    """Quaternion d'un soleil à l'azimut `az_deg` (horaire depuis le nord) et élévation donnée."""
    a, e = math.radians(az_deg), math.radians(elev_deg)
    to_sun = Vector((math.sin(a) * math.cos(e), math.cos(a) * math.cos(e), math.sin(e)))
    return (-to_sun).to_track_quat("-Z", "Y")


def make_camera(
    name: str, loc: tuple[float, float, float], az: float, elev: float, pano: bool
) -> Any:
    """Crée une caméra Blender ; `pano` : caméra panoramique équirectangulaire."""
    cam = bpy.data.cameras.new(name)
    if pano:
        cam.type = "PANO"
        try:
            cam.panorama_type = "EQUIRECTANGULAR"  # Blender >= 4.0
        except (AttributeError, TypeError):
            cam.cycles.panorama_type = "EQUIRECTANGULAR"  # Blender 3.x
        cam.clip_start, cam.clip_end = 0.05, 20000.0
    else:
        cam.lens_unit = "FOV"
        cam.angle = math.radians(70.0)
        cam.clip_start, cam.clip_end = 0.05, 20000.0
    obj = bpy.data.objects.new(name, cam)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = loc
    # caméra Blender : regarde vers -Z ; rotation X de 90° => regarde vers +Y (nord) ;
    # rotation Z de -azimut => cap horaire depuis le nord.
    obj.rotation_euler = (math.radians(90.0 + elev), 0.0, math.radians(-az))
    return obj


def setup_world() -> None:
    """Crée le monde Blender : ciel procédural, ou couleur de repli."""
    world = bpy.data.worlds.new("VueTerrainSky")
    if bpy.app.version < (5, 0, 0):  # Blender 5 : arbre de nœuds toujours présent
        world.use_nodes = True
    nt = world.node_tree
    bg = nt.nodes.get("Background")
    try:
        sky = nt.nodes.new("ShaderNodeTexSky")
        for sky_type in ("NISHITA", "MULTIPLE_SCATTERING"):  # Blender 3/4 puis 5
            try:
                sky.sky_type = sky_type
                break
            except (AttributeError, TypeError):
                continue
        with contextlib.suppress(AttributeError, TypeError):
            sky.sun_elevation = math.radians(SUN_ELEV)
        with contextlib.suppress(AttributeError, TypeError):
            sky.sun_rotation = math.radians(SUN_AZ)  # azimut horaire depuis le nord (vérifié)
        nt.links.new(sky.outputs["Color"], bg.inputs["Color"])
    except Exception:  # noqa: BLE001 - ciel de repli uni
        bg.inputs["Color"].default_value = (0.55, 0.7, 0.95, 1.0)
    bg.inputs["Strength"].default_value = 0.04
    bpy.context.scene.world = world


def terrain_bounds() -> tuple[Vector, Vector]:
    """(min, max) des maillages importés, en coordonnées monde Blender."""
    pts: list[Vector] = []
    for o in bpy.context.scene.objects:
        if o.type == "MESH":
            pts.extend(o.matrix_world @ v.co for v in o.data.vertices)
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return lo, hi


def add_ground_plane(z: float, size: float = 40000.0) -> None:
    """Grand plan de sol neutre : remplace le fond sombre sous l'horizon."""
    me = bpy.data.meshes.new("Sol")
    h = size / 2
    me.from_pydata([(-h, -h, z), (h, -h, z), (h, h, z), (-h, h, z)], [], [(0, 1, 2, 3)])
    obj = bpy.data.objects.new("Sol", me)
    bpy.context.scene.collection.objects.link(obj)
    mat = bpy.data.materials.new("SolNeutre")
    if bpy.app.version < (5, 0, 0):
        mat.use_nodes = True
    bsdf = mat.node_tree.nodes["Principled BSDF"]
    bsdf.inputs["Base Color"].default_value = (0.14, 0.16, 0.09, 1.0)
    bsdf.inputs["Roughness"].default_value = 1.0
    me.materials.append(mat)


def heading_for(vp: dict, forced: float | None) -> float:
    """Azimut de visée : option forcée, sinon défaut du point de vue, sinon secteur ou sud."""
    if forced is not None:
        return forced
    if vp.get("default_azimuth_deg") is not None:
        return float(vp["default_azimuth_deg"])
    secs = vp.get("sectors") or []
    if secs:
        s, e = float(secs[0]["az_start"]), float(secs[0]["az_end"])
        return (s + ((e - s) % 360.0) / 2.0) % 360.0
    return 180.0


def render_to(scene: Any, cam: Any, path: Path, w: int, h: int, samples: int) -> None:
    """Rend la vue de la caméra `cam` vers le fichier PNG `path`."""
    scene.camera = cam
    scene.render.resolution_x, scene.render.resolution_y = w, h
    scene.render.resolution_percentage = 100
    scene.render.filepath = str(path)
    scene.render.image_settings.file_format = "PNG"
    bpy.ops.render.render(write_still=True)
    print(f"[import_blender] rendu : {path}")


def main() -> None:
    """Point d'entrée : importe le GLB, pose soleil et caméras, rend si demandé."""
    a = parse_args()
    folder = Path(a.folder).resolve()
    meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
    glb = folder / ("scene_objets.glb" if a.with_objects else "terrain.glb")
    if not glb.exists():
        raise SystemExit(f"fichier introuvable : {glb}")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(glb))
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = a.samples
    with contextlib.suppress(AttributeError):
        scene.cycles.use_denoising = False
    with contextlib.suppress(TypeError, AttributeError):
        scene.view_settings.view_transform = "Standard"  # couleurs de l'ortho fidèles
    setup_world()

    sun_data = bpy.data.lights.new("Soleil", "SUN")
    sun_data.energy = 1.0
    sun = bpy.data.objects.new("Soleil", sun_data)
    scene.collection.objects.link(sun)
    sun.rotation_mode = "QUATERNION"
    sun.rotation_quaternion = sun_rotation(SUN_AZ, SUN_ELEV)

    lo, hi = terrain_bounds()
    add_ground_plane(lo.z - 0.5)  # sous le point le plus bas : une cuvette n'est jamais cachée
    vps = meta.get("viewpoints", [])
    if a.viewpoint:
        vps = [v for v in vps if v["id"] == a.viewpoint]
    if not vps:
        print("[import_blender] aucun point de vue dans metadata.json : pas de caméra créée")
    first = None
    centre = (lo + hi) / 2
    span = max(hi.x - lo.x, hi.y - lo.y)
    over = make_camera(
        "Vue_ensemble", (centre.x, centre.y - 0.9 * span, hi.z + 0.8 * span), 0.0, 0.0, pano=False
    )
    over.rotation_euler = (math.radians(48.0), 0.0, 0.0)  # depuis le sud, regarde vers le nord
    over.data.clip_end = 100000.0
    first = over
    if a.render:
        (folder / "renders").mkdir(exist_ok=True)
        render_to(
            scene,
            over,
            folder / "renders" / "render_overview.png",
            a.width,
            a.width * 9 // 16,
            a.samples,
        )
    for vp in vps:
        loc = (float(vp["x_local"]), float(vp["y_local"]), float(vp["eye_z_local"]))
        az = heading_for(vp, a.azimuth)
        above = vp.get("dsm_minus_dtm_m")
        if above is not None and above > float(vp.get("eye_height", 1.1)):
            print(
                f"[import_blender] ATTENTION {vp['id']} : le MNS dépasse le MNT de {above:.1f} m "
                "au point de vue (arbre/bâti) ; l'œil est posé sur le MNT, donc la caméra est "
                "à l'intérieur de la surface affichée. Déplacer le point de vue ou utiliser le MNT."
            )
        persp = make_camera(f"Cam_{vp['id']}", loc, az, 0.0, pano=False)
        pano = make_camera(f"Pano_{vp['id']}", loc, 180.0, 0.0, pano=True)  # colonne 0 = nord
        print(f"[import_blender] {vp['id']} : œil local {loc}, visée {az:.0f}°")
        if a.render:
            out = folder / "renders"
            out.mkdir(exist_ok=True)
            render_to(
                scene,
                persp,
                out / f"render_{vp['id']}_persp.png",
                a.width,
                a.width * 9 // 16,
                a.samples,
            )
            render_to(
                scene,
                pano,
                out / f"render_{vp['id']}_pano.png",
                a.pano_width,
                a.pano_width // 2,
                a.samples,
            )
    if first is not None:
        scene.camera = first
    if a.save:
        bpy.ops.wm.save_as_mainfile(filepath=str(Path(a.save).resolve()))
    print(f"[import_blender] terminé : {glb.name} importé, {len(vps)} point(s) de vue")


if __name__ == "__main__":
    main()
