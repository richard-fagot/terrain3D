"""Objets placés dans la scène (abri, cabane, poteau…)."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from enum import StrEnum

import numpy as np
from numpy.typing import NDArray


class ObjectShape(StrEnum):
    """Forme d'un objet : boîte, cylindre ou maillage importé (glTF/OBJ)."""

    BOX = "box"
    CYLINDER = "cylinder"
    MESH = "mesh"  # fichier glTF/OBJ importé ; dimensions = boîte englobante


@dataclass(frozen=True, slots=True)
class SceneObject:
    """Objet posé au sol.

    (x, y) : centre de l'emprise au sol, Lambert-93. `base_z` = altitude du pied
    (remplie depuis le MNT si None). Pour un BOX : width (X local avant rotation),
    depth (Y local), height. Pour un CYLINDER : radius, height. `rotation_deg` est
    un angle horaire vu du dessus (comme un azimut) appliqué à l'objet.
    """

    id: str
    shape: ObjectShape
    x: float
    y: float
    height: float
    width: float = 0.0
    depth: float = 0.0
    radius: float = 0.0
    rotation_deg: float = 0.0
    color: str = "#8B5A2B"
    mesh_path: str | None = None
    base_z: float | None = None
    name: str = ""

    def __post_init__(self) -> None:
        """Valide les dimensions selon la forme (hauteur, rayon, largeur, profondeur)."""
        if self.height <= 0:
            raise ValueError("height doit être > 0")
        if self.shape is ObjectShape.CYLINDER and self.radius <= 0:
            raise ValueError("radius doit être > 0 pour un cylindre")
        if self.shape in (ObjectShape.BOX, ObjectShape.MESH) and (
            self.width <= 0 or self.depth <= 0
        ):
            raise ValueError("width et depth doivent être > 0 pour une boîte / un mesh")

    def moved_to(self, x: float, y: float, base_z: float | None = None) -> SceneObject:
        """Copie de l'objet déplacé en (x, y), avec `base_z` optionnel."""
        return replace(self, x=x, y=y, base_z=base_z)

    def footprint_xy(self, n_cyl: int = 16) -> NDArray[np.float64]:
        """Polygone de l'emprise au sol (N, 2), coordonnées monde, sens trigonométrique."""
        if self.shape is ObjectShape.CYLINDER:
            t = np.linspace(0, 2 * math.pi, n_cyl, endpoint=False)
            return np.stack([self.x + self.radius * np.cos(t), self.y + self.radius * np.sin(t)], 1)
        hw, hd = self.width / 2, self.depth / 2
        local = np.array([[-hw, -hd], [hw, -hd], [hw, hd], [-hw, hd]])
        th = -math.radians(self.rotation_deg)  # horaire -> trigonométrique
        rot = np.array([[math.cos(th), -math.sin(th)], [math.sin(th), math.cos(th)]])
        return local @ rot.T + np.array([self.x, self.y])

    def bounding_corners(self) -> NDArray[np.float64]:
        """8 coins (8, 3) de la boîte englobante orientée, coordonnées monde.

        Nécessite `base_z`. Pour un cylindre : boîte carrée de côté 2·radius.
        """
        if self.base_z is None:
            raise ValueError(f"Objet {self.id}: base_z non renseigné")
        if self.shape is ObjectShape.CYLINDER:
            sq = replace(self, shape=ObjectShape.BOX, width=2 * self.radius, depth=2 * self.radius)
            fp = sq.footprint_xy()
        else:
            fp = self.footprint_xy()
        z0, z1 = self.base_z, self.base_z + self.height
        return np.vstack(
            [np.column_stack([fp, np.full(4, z0)]), np.column_stack([fp, np.full(4, z1)])]
        )
