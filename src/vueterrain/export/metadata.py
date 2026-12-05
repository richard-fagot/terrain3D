"""Métadonnées d'export : origine L93, attributions, points de vue, objets, provenance."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

from vueterrain.credits import ALL_ATTRIBUTIONS, ATTRIBUTION_IGN
from vueterrain.domain import Provenance, SceneObject, TerrainScene, Viewpoint

DEFAULT_ATTRIBUTION = ATTRIBUTION_IGN
MANDATORY_ATTRIBUTIONS = ALL_ATTRIBUTIONS  # les 4 mentions imposées (CLAUDE.md)
FORMAT_VERSION = 1

AXES_NOTE = (
    "terrain.glb / scene_objets.glb : norme glTF, Y haut ; (x, y, z)_glTF = (est, altitude, -nord) "
    "en mètres, relatifs à l'origine. terrain.obj / terrain.ply : Z haut (x = est, y = nord, "
    "z = altitude), mêmes unités. Monde L93 = local + origine (voir `frame`)."
)


def collect_provenance(scene: TerrainScene) -> list[Provenance]:
    """Provenances de toutes les couches de la scène (MNT, MNS, ortho, DEM et ortho de
    l'anneau intermédiaire, relief lointain)."""
    out: list[Provenance] = []
    for r in (scene.dtm, scene.dsm, scene.ortho, *scene.mid_dems, scene.mid_ortho, scene.far_dem):
        if r is not None:
            out.extend(r.provenance)
    return out


def attributions(prov: Sequence[Provenance]) -> list[str]:
    """Les 4 mentions obligatoires, puis le détail des sources effectivement utilisées."""
    seen: dict[str, None] = dict.fromkeys(MANDATORY_ATTRIBUTIONS)
    for p in prov:
        if p.attribution:
            has_lic = not p.license or p.license.lower() in p.attribution.lower()
            seen[p.attribution if has_lic else f"{p.attribution} – {p.license}"] = None
    return list(seen)


def viewpoint_record(vp: Viewpoint, scene: TerrainScene) -> dict[str, Any]:
    """Enregistrement JSON d'un point de vue : altitudes, œil, MNS − MNT, repère local."""
    gz = vp.ground_z if vp.ground_z is not None else scene.ground_z(vp.x, vp.y)
    fr = scene.frame
    eye_z = gz + vp.eye_height
    surf = float(scene.dsm.sample(vp.x, vp.y)[0])
    above = None if surf != surf else surf - gz  # MNS - MNT au point de vue (m)
    default_az = None
    if vp.sectors:
        s = vp.sectors[0]
        default_az = (s.az_start + ((s.az_end - s.az_start) % 360.0) / 2.0) % 360.0
    return {
        "id": vp.id,
        "label": vp.label,
        "x": vp.x,
        "y": vp.y,
        "ground_z": gz,
        "eye_height": vp.eye_height,
        "eye_z": eye_z,
        "eye_on": "dtm (sol nu) ; le maillage affiché est le MNS",
        "dsm_minus_dtm_m": above,
        "x_local": vp.x - fr.origin_x,
        "y_local": vp.y - fr.origin_y,
        "eye_z_local": eye_z - fr.origin_z,
        "weight": vp.weight,
        "sectors": [
            {
                "az_start": s.az_start,
                "az_end": s.az_end,
                "falloff_deg": s.falloff_deg,
                "label": s.label,
            }
            for s in vp.sectors
        ],
        "default_azimuth_deg": default_az,
    }


def object_record(obj: SceneObject) -> dict[str, Any]:
    """Enregistrement JSON d'un objet (forme sous forme de texte)."""
    d = asdict(obj)
    d["shape"] = obj.shape.value
    return d


def build_metadata(
    scene: TerrainScene,
    extent: dict[str, Any],
    viewpoints: Sequence[Viewpoint],
    objects: Sequence[SceneObject],
    mesh_stats: dict[str, Any],
    files: Sequence[str],
) -> dict[str, Any]:
    """Dictionnaire de `metadata.json` : repère, attributions, provenance, maillage, objets."""
    prov = collect_provenance(scene)
    fr = scene.frame
    return {
        "format_version": FORMAT_VERSION,
        "generator": "VueTerrain",
        "generated_utc": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "crs": fr.crs,
        "vertical_datum": "NGF-IGN69",
        "frame": fr.to_dict(),
        "bbox": scene.bbox.to_dict(),
        "mesh_extent": extent,
        "axes": AXES_NOTE,
        "attributions": attributions(prov),
        "licenses": sorted({p.license for p in prov if p.license}),
        "provenance": [asdict(p) for p in prov],
        "warnings": list(scene.warnings),
        "mesh": mesh_stats,
        "viewpoints": [viewpoint_record(v, scene) for v in viewpoints],
        "objects": [object_record(o) for o in objects],
        "files": list(files),
    }


def gltf_extras(meta: dict[str, Any]) -> dict[str, Any]:
    """Sous-ensemble de metadata.json placé dans `scenes[0].extras` du GLB (clé `vueterrain`)."""
    fr = meta["frame"]
    return {
        "vueterrain": {
            "format_version": meta["format_version"],
            "crs": meta["crs"],
            "vertical_datum": meta["vertical_datum"],
            "origin_l93": {"x": fr["origin_x"], "y": fr["origin_y"], "z": fr["origin_z"]},
            "bbox": meta["bbox"],
            "mesh_extent": meta["mesh_extent"],
            "axes": meta["axes"],
            "attributions": meta["attributions"],
            "licenses": meta["licenses"],
            "generated_utc": meta["generated_utc"],
        }
    }
