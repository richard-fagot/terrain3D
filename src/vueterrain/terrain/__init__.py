"""Maillage du terrain, décimation adaptative et texture (ADR 0007)."""

from vueterrain.terrain.build import TexturedTerrain, build_textured_terrain, to_trimesh
from vueterrain.terrain.mesh import TerrainMesh, build_terrain_mesh, vertical_error
from vueterrain.terrain.query import heights_at
from vueterrain.terrain.texture import TerrainTexture, build_texture

__all__ = [
    "TerrainMesh",
    "TerrainTexture",
    "TexturedTerrain",
    "build_terrain_mesh",
    "build_texture",
    "build_textured_terrain",
    "heights_at",
    "to_trimesh",
    "vertical_error",
]
