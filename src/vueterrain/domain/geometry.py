"""Géométrie de base : emprise (Bbox) et repère local.

Conventions (voir CLAUDE.md, section « Conventions géométriques ») :

* Coordonnées « monde » : Lambert-93 (EPSG:2154), mètres ; altitudes NGF-IGN69.
* Coordonnées « locales » : origine au centre de la bbox (x_local = x - origin_x, etc.),
  axes X = est, Y = nord, Z = haut. Utilisées pour tous les maillages (précision float32).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray

DEFAULT_CRS = "EPSG:2154"


@dataclass(frozen=True, slots=True)
class Bbox:
    """Emprise rectangulaire alignée sur les axes, dans un CRS projeté (mètres)."""

    xmin: float
    ymin: float
    xmax: float
    ymax: float
    crs: str = DEFAULT_CRS

    def __post_init__(self) -> None:
        """Vérifie que la bbox n'est pas dégénérée (xmax > xmin et ymax > ymin)."""
        if not (self.xmax > self.xmin and self.ymax > self.ymin):
            raise ValueError(f"Bbox dégénérée : {self}")

    @property
    def width(self) -> float:
        """Largeur en mètres."""
        return self.xmax - self.xmin

    @property
    def height(self) -> float:
        """Hauteur en mètres."""
        return self.ymax - self.ymin

    @property
    def area(self) -> float:
        """Surface en mètres carrés."""
        return self.width * self.height

    @property
    def center(self) -> tuple[float, float]:
        """Centre (x, y)."""
        return ((self.xmin + self.xmax) / 2.0, (self.ymin + self.ymax) / 2.0)

    def buffer(self, distance: float) -> Bbox:
        """Bbox agrandie de `distance` mètres de chaque côté."""
        return Bbox(
            self.xmin - distance,
            self.ymin - distance,
            self.xmax + distance,
            self.ymax + distance,
            self.crs,
        )

    def snap(self, resolution: float) -> Bbox:
        """Bbox étendue pour tomber sur une grille de pas `resolution` (multiple exact)."""
        r = resolution
        return Bbox(
            float(np.floor(self.xmin / r) * r),
            float(np.floor(self.ymin / r) * r),
            float(np.ceil(self.xmax / r) * r),
            float(np.ceil(self.ymax / r) * r),
            self.crs,
        )

    def contains(self, x: float, y: float) -> bool:
        """Vrai si le point (x, y) est dans la bbox, bords inclus."""
        return self.xmin <= x <= self.xmax and self.ymin <= y <= self.ymax

    def cache_key(self) -> str:
        """Représentation stable, au centimètre, pour indexer un cache."""
        return f"{self.crs}:{self.xmin:.2f},{self.ymin:.2f},{self.xmax:.2f},{self.ymax:.2f}"

    def to_dict(self) -> dict[str, float | str]:
        """Sérialise la bbox en dictionnaire JSON."""
        return {
            "xmin": self.xmin,
            "ymin": self.ymin,
            "xmax": self.xmax,
            "ymax": self.ymax,
            "crs": self.crs,
        }

    @staticmethod
    def from_dict(d: dict[str, float | str]) -> Bbox:
        """Reconstruit une bbox depuis `to_dict`."""
        return Bbox(
            float(d["xmin"]),
            float(d["ymin"]),
            float(d["xmax"]),
            float(d["ymax"]),
            str(d.get("crs", DEFAULT_CRS)),
        )

    @staticmethod
    def around(x: float, y: float, half_size: float, crs: str = DEFAULT_CRS) -> Bbox:
        """Bbox carrée de demi-côté `half_size` centrée sur (x, y)."""
        return Bbox(x - half_size, y - half_size, x + half_size, y + half_size, crs)


@dataclass(frozen=True, slots=True)
class LocalFrame:
    """Repère local centré : monde (L93) <-> local (mètres, origine = centre de bbox).

    `origin_z` est soustrait aux altitudes pour garder des Z petits (souvent 0 ou
    l'altitude minimale du terrain arrondie au mètre).
    """

    origin_x: float
    origin_y: float
    origin_z: float = 0.0
    crs: str = DEFAULT_CRS

    @staticmethod
    def from_bbox(bbox: Bbox, origin_z: float = 0.0) -> LocalFrame:
        """Repère local centré sur le centre de `bbox`, à l'altitude `origin_z`."""
        cx, cy = bbox.center
        return LocalFrame(cx, cy, origin_z, bbox.crs)

    def to_local(self, x: ArrayLike, y: ArrayLike, z: ArrayLike = 0.0) -> NDArray[np.float64]:
        """Retourne un tableau (..., 3) de coordonnées locales."""
        xa, ya, za = np.broadcast_arrays(
            np.asarray(x, dtype=np.float64),
            np.asarray(y, dtype=np.float64),
            np.asarray(z, dtype=np.float64),
        )
        return np.stack([xa - self.origin_x, ya - self.origin_y, za - self.origin_z], axis=-1)

    def to_world(self, xyz_local: ArrayLike) -> NDArray[np.float64]:
        """Convertit des coordonnées locales en coordonnées monde (L93, NGF)."""
        p = np.asarray(xyz_local, dtype=np.float64)
        return p + np.array([self.origin_x, self.origin_y, self.origin_z])

    def to_dict(self) -> dict[str, float | str]:
        """Sérialise le repère en dictionnaire JSON."""
        return {
            "origin_x": self.origin_x,
            "origin_y": self.origin_y,
            "origin_z": self.origin_z,
            "crs": self.crs,
        }
