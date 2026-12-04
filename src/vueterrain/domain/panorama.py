"""Panorama équirectangulaire et buffers de rendu.

Convention de pixels :
* colonne c couvre l'azimut [c·az_res, (c+1)·az_res) ; colonne 0 commence au NORD,
  l'azimut croît vers la droite (sens horaire, comme en regardant autour de soi).
* ligne r couvre l'élévation (el_max - r·el_res) -> (el_max - (r+1)·el_res) ;
  ligne 0 = élévation la plus haute.
* Le centre du pixel (r, c) est à az = (c + 0.5)·az_res, el = el_max - (r + 0.5)·el_res.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import IntEnum

import numpy as np
from numpy.typing import ArrayLike, NDArray


class SurfaceClass(IntEnum):
    """Classe du premier élément touché par le rayon (buffer ID)."""

    SKY = 0
    NEAR_GROUND = 1  # sol nu (MNT) de la zone proche
    ABOVE_GROUND = 2  # sursol (MNS - MNT > seuil) : arbres, bâti, haies
    FAR_HORIZON = 3  # relief lointain (DEM étendu)
    OBJECT_BASE = 100  # objet i (0-based) -> OBJECT_BASE + i


@dataclass(frozen=True, slots=True)
class PanoramaSpec:
    """Grille du panorama équirectangulaire (0,1° par défaut, −20° à +30° en élévation)."""

    az_res_deg: float = 0.1
    el_res_deg: float = 0.1
    el_min_deg: float = -20.0
    el_max_deg: float = 30.0
    az_start_deg: float = 0.0  # réservé (panoramas partiels) ; 0 = tour complet depuis le nord
    az_span_deg: float = 360.0

    @property
    def width(self) -> int:
        """Nombre de colonnes (une par pas d'azimut)."""
        return int(round(self.az_span_deg / self.az_res_deg))

    @property
    def height(self) -> int:
        """Nombre de lignes (une par pas d'élévation)."""
        return int(round((self.el_max_deg - self.el_min_deg) / self.el_res_deg))

    def azimuths(self) -> NDArray[np.float64]:
        """Azimut du centre de chaque colonne (°)."""
        return np.mod(self.az_start_deg + (np.arange(self.width) + 0.5) * self.az_res_deg, 360.0)

    def elevations(self) -> NDArray[np.float64]:
        """Élévation du centre de chaque ligne (°)."""
        rows = np.arange(self.height, dtype=np.float64)
        return np.asarray(self.el_max_deg - (rows + 0.5) * self.el_res_deg, dtype=np.float64)

    def angle_to_pixel(
        self, az_deg: ArrayLike, el_deg: ArrayLike
    ) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        """(az, el) -> (ligne, colonne) continues (centre de pixel = entier)."""
        c = np.mod(np.asarray(az_deg, dtype=np.float64) - self.az_start_deg, 360.0)
        c = c / self.az_res_deg - 0.5
        r = (self.el_max_deg - np.asarray(el_deg, dtype=np.float64)) / self.el_res_deg - 0.5
        return r, c

    def pixel_solid_angle(self) -> NDArray[np.float64]:
        """Angle solide (sr) d'un pixel de chaque ligne, forme (height,)."""
        el_top = np.radians(self.el_max_deg - np.arange(self.height) * self.el_res_deg)
        el_bot = el_top - math.radians(self.el_res_deg)
        return math.radians(self.az_res_deg) * (np.sin(el_top) - np.sin(el_bot))


@dataclass(slots=True)
class PanoramaBuffers:
    """Buffers d'un rendu panoramique, tous de forme (spec.height, spec.width[, 3]).

    * depth : distance euclidienne œil -> point touché (m) ; +inf pour le ciel.
    * ids : SurfaceClass ou OBJECT_BASE + index d'objet (int32).
    * color : RGB uint8, optionnel (None si non calculé).
    """

    spec: PanoramaSpec
    depth: NDArray[np.float32]
    ids: NDArray[np.int32]
    color: NDArray[np.uint8] | None = None
    viewpoint_id: str = ""

    def __post_init__(self) -> None:
        """Vérifie que les buffers ont la forme de `spec` (et `color` H × W × 3 si présent)."""
        expected = (self.spec.height, self.spec.width)
        if self.depth.shape != expected or self.ids.shape != expected:
            raise ValueError(f"Buffers de forme {self.depth.shape}/{self.ids.shape} != {expected}")
        if self.color is not None and self.color.shape != (*expected, 3):
            raise ValueError("color doit être (H, W, 3)")

    def object_mask(self, object_index: int) -> NDArray[np.bool_]:
        """Masque des pixels de l'objet d'index `object_index` (ID 100 + i)."""
        return self.ids == SurfaceClass.OBJECT_BASE + object_index
