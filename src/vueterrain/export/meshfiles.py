"""Écriture des maillages : GLB (Y haut, norme glTF), OBJ+MTL+JPG et PLY (Z haut, repère local)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import trimesh

from vueterrain.terrain import TerrainTexture, TexturedTerrain

# local (E, N, Up) -> glTF (E, Up, -N) : rotation propre (det = +1), orientation des faces conservée
LOCAL_TO_GLTF = np.array(
    [[1.0, 0.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, -1.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
)
GLTF_TO_LOCAL = np.linalg.inv(LOCAL_TO_GLTF)


def to_gltf_axes(mesh: trimesh.Trimesh, texture: TerrainTexture | None = None) -> trimesh.Trimesh:
    """Maillage en repère glTF (Y haut, (est, altitude, −nord)), normales lissées."""
    out = mesh.copy()
    if texture is not None and isinstance(out.visual, trimesh.visual.TextureVisuals):
        # copy() ré-encode l'image en PIL « sans format » : on remet le JPEG d'origine
        out.visual.material.baseColorTexture = texture.image
    _ = out.vertex_normals  # normales lissées exportées
    out.apply_transform(LOCAL_TO_GLTF)
    return out


def write_glb(
    terrain: TexturedTerrain,
    path: Path,
    extras: dict[str, Any],
    objects: Sequence[trimesh.Trimesh] = (),
) -> Path:
    """GLB : terrain (+ objets) ; `extras` est placé dans `scenes[0].extras` du glTF."""
    scene = trimesh.Scene(metadata=extras)
    scene.add_geometry(
        to_gltf_axes(terrain.trimesh, terrain.texture), node_name="terrain", geom_name="terrain"
    )
    for i, om in enumerate(objects):
        name = str(om.metadata.get("object_id", f"objet_{i}"))
        scene.add_geometry(to_gltf_axes(om), node_name=name, geom_name=name)
    Path(path).write_bytes(scene.export(file_type="glb"))
    return Path(path)


def read_glb_local(path: Path) -> tuple[trimesh.Trimesh, dict[str, Any]]:
    """Relit un terrain.glb : (maillage du terrain en repère local Z haut, extras)."""
    scene = trimesh.load(path, force="scene")
    assert isinstance(scene, trimesh.Scene)
    geom = scene.geometry["terrain"].copy()
    geom.apply_transform(GLTF_TO_LOCAL)
    return geom, dict(scene.metadata)


def write_obj(
    terrain: TexturedTerrain, path: Path, texture_name: str = "terrain.jpg", header: str = ""
) -> list[Path]:
    """OBJ + MTL + JPG (Z haut, repère local). UV par sommet, sans normales."""
    path = Path(path)
    mesh = terrain.trimesh
    v = np.asarray(mesh.vertices, dtype=np.float64)
    f = np.asarray(mesh.faces, dtype=np.int64) + 1
    tex: TerrainTexture | None = terrain.texture
    mtl = path.with_suffix(".mtl")
    lines = [f"# {line}" for line in header.splitlines()]
    lines.append(f"mtllib {mtl.name}")
    with path.open("w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
        np.savetxt(fh, v, fmt="v %.4f %.4f %.4f")
        if tex is not None:
            uv = np.asarray(mesh.visual.uv, dtype=np.float64)  # type: ignore[union-attr]
            np.savetxt(fh, uv, fmt="vt %.6f %.6f")
        fh.write("o terrain\nusemtl terrain\ns 1\n")
        if tex is not None:
            np.savetxt(
                fh,
                np.column_stack([f[:, 0], f[:, 0], f[:, 1], f[:, 1], f[:, 2], f[:, 2]]),
                fmt="f %d/%d %d/%d %d/%d",
            )
        else:
            np.savetxt(fh, f, fmt="f %d %d %d")
    out = [path]
    mtl_lines = ["newmtl terrain", "Ka 1 1 1", "Kd 1 1 1", "Ks 0 0 0", "d 1", "illum 1"]
    if tex is not None:
        jpg = path.with_name(texture_name)
        jpg.write_bytes(tex.jpeg)
        mtl_lines.append(f"map_Kd {jpg.name}")
        out += [mtl, jpg]
    else:
        mtl_lines[2] = "Kd 0.59 0.55 0.47"
        out.append(mtl)
    mtl.write_text("\n".join(mtl_lines) + "\n", encoding="utf-8")
    return out


def write_ply(terrain: TexturedTerrain, path: Path, comment: str = "") -> Path:
    """PLY binaire avec couleurs de sommet échantillonnées dans la texture (PLY n'a pas d'UV)."""
    mesh = terrain.trimesh.copy()
    tex = terrain.texture
    if tex is not None:
        uv = np.asarray(terrain.trimesh.visual.uv)  # type: ignore[union-attr]
        w, h = tex.image.size
        px = np.clip(np.floor(uv[:, 0] * w).astype(int), 0, w - 1)
        py = np.clip(np.floor((1.0 - uv[:, 1]) * h).astype(int), 0, h - 1)
        rgb = np.asarray(tex.image.convert("RGB"))[py, px]
        mesh.visual = trimesh.visual.ColorVisuals(
            mesh, vertex_colors=np.column_stack([rgb, np.full(len(rgb), 255, np.uint8)])
        )
    data = bytes(mesh.export(file_type="ply"))  # type: ignore[arg-type]
    if comment:  # lignes `comment` juste après la ligne `format` de l'en-tête
        marker = b"format "
        i = data.index(marker)
        j = data.index(b"\n", i) + 1
        ascii_comment = comment.replace("©", "(c)").replace("–", "-")  # en-tête PLY = ASCII
        lines = "".join(f"comment {ln}\n" for ln in ascii_comment.splitlines()).encode(
            "ascii", "replace"
        )
        data = data[:j] + lines + data[j:]
    Path(path).write_bytes(data)
    return Path(path)


def dump_json(path: Path, data: dict[str, Any]) -> Path:
    """Écrit `data` en JSON UTF-8 (indentation 2) et retourne le chemin."""
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return Path(path)
