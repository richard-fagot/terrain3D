"""Objets de la scène : catalogue paramétrique, pose sur MNT, maillages, import glTF/OBJ."""

from vueterrain.objects.catalog import CATALOG, ObjectTemplate, make_object
from vueterrain.objects.mesh import (
    ground_base_z,
    import_mesh_object,
    object_mesh,
    place_on_terrain,
)

__all__ = [
    "CATALOG",
    "ObjectTemplate",
    "ground_base_z",
    "import_mesh_object",
    "make_object",
    "object_mesh",
    "place_on_terrain",
]
