"""Maillage trimesh d'un `SceneObject`, pose sur le MNT et import glTF/OBJ.

Pose (`ground_base_z`) : par défaut `base_z` = **minimum du MNT sur l'emprise** de l'objet. Choix :
l'objet ne flotte jamais (pas de jour sous le pied côté aval), le côté amont est enterré ; le
sommet est ainsi au plus haut, ce qui est l'hypothèse prudente pour l'impact visuel. Modes
`center`, `mean`, `max` disponibles.
"""

from __future__ import annotations

import math
from dataclasses import replace
from pathlib import Path
from typing import Literal

import numpy as np
import trimesh

from vueterrain.domain import LocalFrame, ObjectShape, Raster, SceneObject

BaseMode = Literal["min", "center", "mean", "max"]


def ground_base_z(obj: SceneObject, dtm: Raster, mode: BaseMode = "min") -> float:
    """Altitude du pied de `obj` d'après le MNT (échantillonne l'emprise, NaN ignorés)."""
    if mode == "center":
        z = dtm.sample(obj.x, obj.y)
        if np.isnan(z[0]):
            raise ValueError(f"Pas d'altitude MNT sous l'objet {obj.id}")
        return float(z[0])
    # grille régulière dans l'emprise (pas <= résolution du MNT), orientée comme l'objet
    if obj.shape is ObjectShape.CYLINDER:
        half_w = half_d = obj.radius
    else:
        half_w, half_d = obj.width / 2.0, obj.depth / 2.0
    step = dtm.res / 2.0
    nu = int(np.ceil(2 * half_w / step)) + 1
    nv = int(np.ceil(2 * half_d / step)) + 1
    gu, gv = np.meshgrid(np.linspace(-half_w, half_w, nu), np.linspace(-half_d, half_d, nv))
    uu, vv = gu.ravel(), gv.ravel()
    if obj.shape is ObjectShape.CYLINDER:
        inside = uu**2 + vv**2 <= obj.radius**2 + 1e-9
        uu, vv = np.append(uu[inside], 0.0), np.append(vv[inside], 0.0)  # + centre
    th = -math.radians(obj.rotation_deg)  # horaire -> trigonométrique
    arr = np.column_stack(
        [
            obj.x + uu * math.cos(th) - vv * math.sin(th),
            obj.y + uu * math.sin(th) + vv * math.cos(th),
        ]
    )
    z = dtm.sample(arr[:, 0], arr[:, 1])
    z = z[~np.isnan(z)]
    if z.size == 0:
        raise ValueError(f"Pas d'altitude MNT sous l'objet {obj.id}")
    if mode == "min":
        return float(np.amin(z))
    return float(np.mean(z) if mode == "mean" else np.amax(z))


def place_on_terrain(obj: SceneObject, dtm: Raster, mode: BaseMode = "min") -> SceneObject:
    """Renvoie l'objet avec `base_z` rempli depuis le MNT (inchangé si déjà renseigné)."""
    if obj.base_z is not None:
        return obj
    return replace(obj, base_z=ground_base_z(obj, dtm, mode))


def _hex_to_rgba(color: str) -> np.ndarray:
    c = color.lstrip("#")
    if len(c) != 6:
        return np.array([139, 90, 43, 255], np.uint8)
    return np.array([int(c[i : i + 2], 16) for i in (0, 2, 4)] + [255], np.uint8)


def _load_geometry(path: str | Path, y_up: bool | None) -> trimesh.Trimesh:
    """Charge un glTF/GLB/OBJ en un seul Trimesh, Z haut (glTF = Y haut par défaut)."""
    p = Path(path)
    loaded = trimesh.load(p, force="scene" if p.suffix.lower() in (".glb", ".gltf") else None)
    if isinstance(loaded, trimesh.Scene):
        mesh = loaded.to_mesh() if hasattr(loaded, "to_mesh") else loaded.dump(concatenate=True)
    else:
        mesh = loaded
    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
        raise ValueError(f"{p} ne contient aucune surface maillée")
    mesh = mesh.copy()
    if y_up is None:
        y_up = p.suffix.lower() in (".glb", ".gltf")
    if y_up:  # (x, y, z)_Yup -> (x, -z, y)_Zup
        mesh.vertices = np.column_stack(
            [mesh.vertices[:, 0], -mesh.vertices[:, 2], mesh.vertices[:, 1]]
        )
    return mesh


def import_mesh_object(
    path: str | Path,
    id: str,
    x: float,
    y: float,
    *,
    scale: float = 1.0,
    target_height: float | None = None,
    rotation_deg: float = 0.0,
    y_up: bool | None = None,
    name: str = "",
) -> SceneObject:
    """Importe un glTF/OBJ : width/depth/height viennent de la boîte englobante × échelle.

    `target_height` (m) impose la hauteur finale (échelle uniforme), prioritaire sur `scale`.
    `y_up=None` : Y haut pour glTF/GLB, Z haut pour les autres formats.
    """
    mesh = _load_geometry(path, y_up)
    ext = mesh.bounds[1] - mesh.bounds[0]
    if target_height is not None:
        scale = target_height / float(ext[2])
    return SceneObject(
        id=id,
        shape=ObjectShape.MESH,
        x=x,
        y=y,
        height=float(ext[2]) * scale,
        width=float(ext[0]) * scale,
        depth=float(ext[1]) * scale,
        rotation_deg=rotation_deg,
        mesh_path=str(path),
        name=name or Path(path).stem,
    )


def object_mesh(obj: SceneObject, frame: LocalFrame, y_up: bool | None = None) -> trimesh.Trimesh:
    """Maillage de l'objet en coordonnées locales (Z haut). Nécessite `obj.base_z`.

    Boîte/cylindre : couleur unie `obj.color`. MESH : géométrie importée, mise à l'échelle
    pour remplir exactement (width, depth, height), centrée sur (x, y), pied à `base_z`.
    """
    if obj.base_z is None:
        raise ValueError(f"Objet {obj.id}: base_z non renseigné (place_on_terrain)")
    if obj.shape is ObjectShape.BOX:
        m = trimesh.creation.box(extents=(obj.width, obj.depth, obj.height))
    elif obj.shape is ObjectShape.CYLINDER:
        m = trimesh.creation.cylinder(radius=obj.radius, height=obj.height, sections=32)
    else:
        if not obj.mesh_path:
            raise ValueError(f"Objet {obj.id}: mesh_path manquant")
        m = _load_geometry(obj.mesh_path, y_up)
        lo, hi = m.bounds
        ext = np.maximum(hi - lo, 1e-9)
        m.apply_translation(-(lo + hi) / 2.0)
        m.apply_scale(np.array([obj.width, obj.depth, obj.height]) / ext)
        has_texture = isinstance(m.visual, trimesh.visual.TextureVisuals)
        if not has_texture:
            m.visual = trimesh.visual.ColorVisuals(m, face_colors=_hex_to_rgba(obj.color))
        m.apply_translation([0, 0, obj.height / 2.0])
    if obj.shape is not ObjectShape.MESH:
        m.visual = trimesh.visual.ColorVisuals(m, face_colors=_hex_to_rgba(obj.color))
        m.apply_translation([0, 0, obj.height / 2.0])
    # rotation horaire vue du dessus (azimut) = rotation trigonométrique de -rotation_deg
    rot = trimesh.transformations.rotation_matrix(-math.radians(obj.rotation_deg), [0, 0, 1])
    m.apply_transform(rot)
    m.apply_translation(
        [obj.x - frame.origin_x, obj.y - frame.origin_y, obj.base_z - frame.origin_z]
    )
    m.metadata["object_id"] = obj.id
    m.metadata["name"] = obj.name or obj.id
    return m
