"""Assemblage maillage + texture -> `trimesh.Trimesh` texturé (repère local Z haut)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import trimesh
from trimesh.visual.material import PBRMaterial

from vueterrain.domain import TerrainScene
from vueterrain.terrain.mesh import TerrainMesh, build_terrain_mesh
from vueterrain.terrain.texture import DEFAULT_MAX_SIZE, TerrainTexture, build_texture


@dataclass(slots=True)
class TexturedTerrain:
    """Maillage, texture et maillage `trimesh` prêts à l'export."""

    mesh: TerrainMesh
    texture: TerrainTexture | None
    trimesh: trimesh.Trimesh  # coordonnées locales, Z haut, UV planaires


def to_trimesh(mesh: TerrainMesh, texture: TerrainTexture | None) -> trimesh.Trimesh:
    """Convertit le maillage en `trimesh.Trimesh`, UV planaires si texture."""
    tm = trimesh.Trimesh(
        vertices=mesh.vertices.astype(np.float32),
        faces=mesh.faces,
        process=False,
    )
    if texture is not None:
        xy = mesh.vertices[:, :2].astype(np.float64) + [mesh.frame.origin_x, mesh.frame.origin_y]
        material = PBRMaterial(
            name="ortho",
            baseColorTexture=texture.image,
            metallicFactor=0.0,
            roughnessFactor=1.0,
        )
        tm.visual = trimesh.visual.TextureVisuals(uv=texture.uv(xy), material=material)
    else:
        tm.visual = trimesh.visual.ColorVisuals(
            tm, face_colors=np.tile(np.array([150, 140, 120, 255], np.uint8), (len(tm.faces), 1))
        )
    return tm


def build_textured_terrain(
    scene: TerrainScene,
    viewpoints_xy: Sequence[tuple[float, float]] = (),
    *,
    surface: str = "dsm",
    near_radius: float = 60.0,
    max_error: float = 0.50,
    decimate: bool = True,
    texture_max_size: int = DEFAULT_MAX_SIZE,
    jpeg_quality: int = 90,
    attribution: str = "",
) -> TexturedTerrain:
    """Maillage du MNS (`surface="dsm"`, vue) ou du MNT (`"dtm"`) avec l'ortho en texture."""
    raster = scene.dsm if surface == "dsm" else scene.dtm
    mesh = build_terrain_mesh(
        raster,
        scene.frame,
        viewpoints_xy,
        near_radius=near_radius,
        max_error=max_error,
        decimate=decimate,
    )
    tex = None
    if scene.ortho is not None:
        tex = build_texture(scene.ortho, mesh.extent, texture_max_size, jpeg_quality, attribution)
    return TexturedTerrain(mesh, tex, to_trimesh(mesh, tex))
