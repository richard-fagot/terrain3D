"""Points de vue et secteurs d'intérêt.

Azimut : degrés, 0 = nord, sens horaire (90 = est), dans [0, 360).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import ArrayLike, NDArray

EYE_HEIGHT_SEATED = 1.10
EYE_HEIGHT_STANDING = 1.65


def normalize_azimuth(az: ArrayLike) -> NDArray[np.float64]:
    """Ramène des azimuts dans l'intervalle [0, 360[."""
    return np.mod(np.asarray(az, dtype=np.float64), 360.0)


def angular_distance_to_arc(az: ArrayLike, start: float, end: float) -> NDArray[np.float64]:
    """Distance angulaire (°, >= 0) entre `az` et l'arc [start -> end] parcouru en sens horaire.

    Vaut 0 à l'intérieur de l'arc.
    """
    a = normalize_azimuth(az)
    s = float(normalize_azimuth(start))
    span = float(np.mod(end - start, 360.0))
    if span == 0.0 and end != start:  # arc complet (ex. 0 -> 360)
        return np.zeros_like(a)
    rel = np.mod(a - s, 360.0)
    inside = rel <= span
    d_start = np.minimum(rel, 360.0 - rel)  # distance au bord de départ
    d_end = np.minimum(np.abs(rel - span), 360.0 - np.abs(rel - span))
    return np.where(inside, 0.0, np.minimum(d_start, d_end))


@dataclass(frozen=True, slots=True)
class Sector:
    """Secteur d'intérêt : arc horaire de `az_start` à `az_end`.

    Poids : 1 dans l'arc, décroissance en cosinus sur `falloff_deg` de chaque côté,
    0 au-delà : w(d) = 0.5·(1 + cos(π·d / falloff)) pour d <= falloff.
    """

    az_start: float
    az_end: float
    falloff_deg: float = 30.0
    label: str = ""

    def weight(self, az: ArrayLike) -> NDArray[np.float64]:
        """Poids directionnel : 1 dans l'arc, cosinus jusqu'à `falloff_deg`, puis 0."""
        d = angular_distance_to_arc(az, self.az_start, self.az_end)
        if self.falloff_deg <= 0:
            return (d == 0).astype(np.float64)
        w = 0.5 * (1.0 + np.cos(math.pi * np.clip(d / self.falloff_deg, 0.0, 1.0)))
        return np.where(d <= self.falloff_deg, w, 0.0)


@dataclass(frozen=True, slots=True)
class Viewpoint:
    """Point de vue. (x, y) en Lambert-93 ; l'œil est à ground_z + eye_height.

    `ground_z` est rempli automatiquement depuis le MNT si None.
    `sectors` vide = toutes les directions ont un poids 1.
    """

    id: str
    x: float
    y: float
    eye_height: float = EYE_HEIGHT_SEATED
    sectors: tuple[Sector, ...] = field(default_factory=tuple)
    weight: float = 1.0  # poids dans le score multi-points de vue
    ground_z: float | None = None
    label: str = ""

    @property
    def eye_z(self) -> float:
        """Altitude de l'œil (NGF) : sol plus hauteur d'œil ; ValueError si non posé."""
        if self.ground_z is None:
            raise ValueError(f"Viewpoint {self.id}: ground_z non renseigné (poser sur le MNT)")
        return self.ground_z + self.eye_height

    def sector_weight(self, az: ArrayLike) -> NDArray[np.float64]:
        """Poids directionnel combiné (max sur les secteurs ; 1 partout si aucun secteur)."""
        a = np.asarray(az, dtype=np.float64)
        if not self.sectors:
            return np.ones_like(a)
        return np.max(np.stack([s.weight(a) for s in self.sectors]), axis=0)

    def with_ground(self, ground_z: float) -> Viewpoint:
        """Copie du point de vue posé à l'altitude `ground_z`."""
        return Viewpoint(
            self.id,
            self.x,
            self.y,
            self.eye_height,
            self.sectors,
            self.weight,
            ground_z,
            self.label,
        )
