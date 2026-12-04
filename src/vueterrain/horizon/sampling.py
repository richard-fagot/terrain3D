"""Échantillonnage rapide de rasters le long de rayons (numpy pur)."""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

from vueterrain.domain import EARTH_RADIUS_M, REFRACTION_K, GeoTransform, Raster


def curvature_drop(
    d: float | NDArray[np.float64],
    k: float = REFRACTION_K,
    radius_m: float = EARTH_RADIUS_M,
) -> NDArray[np.float64] | float:
    """Abaissement apparent dû à la courbure terrestre et à la réfraction : d²(1-k)/(2R)."""
    if isinstance(d, float | int):
        return float(d) ** 2 * (1.0 - k) / (2.0 * radius_m)
    return np.asarray(d, dtype=np.float64) ** 2 * (1.0 - k) / (2.0 * radius_m)


def ray_distances(
    res: float,
    max_distance_m: float,
    az_step_deg: float,
    min_step_frac: float = 0.5,
    max_step_frac: float = 1.0,
    start_m: float | None = None,
) -> NDArray[np.float64]:
    """Distances horizontales d'échantillonnage le long d'un rayon (partagées par tous).

    Pas croissant : `step(d) = clip(d·Δaz, min_step_frac·res, max_step_frac·res)`, i.e. le
    pas suit l'écart latéral entre rayons voisins (fin près, grossier loin) mais reste
    plafonné par la résolution du DEM pour ne jamais sauter une crête.
    """
    if res <= 0 or max_distance_m <= 0:
        raise ValueError("res et max_distance_m doivent être > 0")
    lo, hi = min_step_frac * res, max_step_frac * res
    ratio = np.radians(az_step_deg)
    d = lo if start_m is None else max(start_m, 1e-3)
    out: list[float] = []
    # Phase 1 (pas constant lo), phase 2 (géométrique), phase 3 (pas constant hi) : calcul
    # en boucle simple, le nombre d'échantillons reste de l'ordre de quelques milliers.
    while d <= max_distance_m:
        out.append(d)
        d += min(max(d * ratio, lo), hi)
    if not out or out[-1] < max_distance_m - 1e-9:
        out.append(max_distance_m)
    return np.asarray(out, dtype=np.float64)


class GridSampler:
    """Interpolation bilinéaire vectorisée sur un raster 2D (NaN hors emprise).

    Contrairement à `Raster.sample`, la conversion en float64 n'est faite qu'une fois.
    """

    def __init__(self, raster: Raster) -> None:
        """Prépare le raster en float64 contigu ; ValueError si le raster n'est pas 2D."""
        if raster.data.ndim != 2:
            raise ValueError("GridSampler attend un raster 2D")
        self.transform: GeoTransform = raster.transform
        self.data = np.ascontiguousarray(raster.data, dtype=np.float64)
        self.rows, self.cols = raster.shape

    def rc(
        self, x: NDArray[np.float64], y: NDArray[np.float64]
    ) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        """Coordonnées fractionnaires (ligne, colonne) des points (x, y)."""
        return self.transform.xy_to_rc(x, y)

    def inside(self, x: NDArray[np.float64], y: NDArray[np.float64]) -> NDArray[np.bool_]:
        """Masque des points (x, y) situés dans l'emprise du raster."""
        r, c = self.rc(x, y)
        return np.asarray(
            (r >= -0.5) & (r <= self.rows - 0.5) & (c >= -0.5) & (c <= self.cols - 0.5)
        )

    def bilinear(self, x: NDArray[np.float64], y: NDArray[np.float64]) -> NDArray[np.float64]:
        """Interpolation bilinéaire aux points (x, y) ; NaN hors emprise ou nodata voisin."""
        r, c = self.rc(x, y)
        inside = (r >= -0.5) & (r <= self.rows - 0.5) & (c >= -0.5) & (c <= self.cols - 0.5)
        rc_ = np.clip(r, 0, self.rows - 1)
        cc_ = np.clip(c, 0, self.cols - 1)
        r0 = np.minimum(rc_.astype(np.int64), max(self.rows - 2, 0))
        c0 = np.minimum(cc_.astype(np.int64), max(self.cols - 2, 0))
        fr = rc_ - r0
        fc = cc_ - c0
        r1 = np.minimum(r0 + 1, self.rows - 1)
        c1 = np.minimum(c0 + 1, self.cols - 1)
        d = self.data
        top = d[r0, c0] + (d[r0, c1] - d[r0, c0]) * fc
        bot = d[r1, c0] + (d[r1, c1] - d[r1, c0]) * fc
        v = top + (bot - top) * fr
        return np.where(inside, v, np.nan)

    def nearest(self, x: NDArray[np.float64], y: NDArray[np.float64]) -> NDArray[np.float64]:
        """Valeur du pixel le plus proche des points (x, y) ; NaN hors emprise."""
        r, c = self.rc(x, y)
        inside = (r >= -0.5) & (r <= self.rows - 0.5) & (c >= -0.5) & (c <= self.cols - 0.5)
        ri = np.clip(np.rint(r), 0, self.rows - 1).astype(np.int64)
        ci = np.clip(np.rint(c), 0, self.cols - 1).astype(np.int64)
        return np.where(inside, self.data[ri, ci], np.nan)
