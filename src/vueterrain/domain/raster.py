"""Raster géoréférencé minimal, sans I/O (numpy pur).

Convention : ligne 0 = bord NORD, colonne 0 = bord OUEST, pixels carrés de côté `res`.
Le centre du pixel (r, c) est en (x0 + (c + 0.5)·res, y0 - (r + 0.5)·res).
`nodata` est toujours représenté par NaN dans `data` (float32/float64).
Pour une image RGB, `data` a la forme (rows, cols, 3) en uint8.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

import numpy as np
from numpy.typing import ArrayLike, NDArray

from vueterrain.domain.geometry import DEFAULT_CRS, Bbox


@dataclass(frozen=True, slots=True)
class GeoTransform:
    """Transformation affine nord-en-haut sans rotation."""

    x0: float  # bord ouest
    y0: float  # bord nord
    res: float  # taille d'un pixel (m), > 0

    def xy_to_rc(
        self, x: ArrayLike, y: ArrayLike
    ) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        """Coordonnées monde -> (ligne, colonne) continues ; le centre du pixel (0,0) vaut (0,0)."""
        c = (np.asarray(x, dtype=np.float64) - self.x0) / self.res - 0.5
        r = (self.y0 - np.asarray(y, dtype=np.float64)) / self.res - 0.5
        return r, c

    def rc_to_xy(
        self, r: ArrayLike, c: ArrayLike
    ) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        """(ligne, colonne) -> centre du pixel en coordonnées monde."""
        x = self.x0 + (np.asarray(c, dtype=np.float64) + 0.5) * self.res
        y = self.y0 - (np.asarray(r, dtype=np.float64) + 0.5) * self.res
        return x, y

    def to_affine_tuple(self) -> tuple[float, float, float, float, float, float]:
        """Coefficients (a, b, c, d, e, f) compatibles `affine.Affine` / rasterio."""
        return (self.res, 0.0, self.x0, 0.0, -self.res, self.y0)


class SurfaceKind(StrEnum):
    """Nature d'une couche : MNT, MNS, ortho ou relief lointain."""

    DTM = "dtm"  # MNT : sol nu
    DSM = "dsm"  # MNS : sursol (végétation, bâti)
    ORTHO = "ortho"  # orthophoto RGB
    FAR_DEM = "far_dem"  # MNT grossier pour l'horizon lointain


@dataclass(frozen=True, slots=True)
class Provenance:
    """Traçabilité d'une donnée téléchargée (affichée dans le rapport et les exports)."""

    source: str  # ex. "IGN Géoplateforme WMS-R"
    layer: str  # nom de couche réel, issu de GetCapabilities
    url: str  # endpoint
    resolution: float  # m
    license: str  # ex. "Licence Ouverte Etalab 2.0"
    attribution: str  # ex. "© IGN"
    fallback_used: bool = False
    nodata_fraction: float = 0.0
    notes: tuple[str, ...] = ()


@dataclass(slots=True)
class Raster:
    """Raster 2D nord en haut, avec géotransformation, CRS et provenance."""

    data: NDArray[np.generic]
    transform: GeoTransform
    crs: str = DEFAULT_CRS
    provenance: tuple[Provenance, ...] = field(default_factory=tuple)

    @property
    def shape(self) -> tuple[int, int]:
        """Forme du raster (lignes, colonnes)."""
        return (int(self.data.shape[0]), int(self.data.shape[1]))

    @property
    def res(self) -> float:
        """Résolution en mètres (pixels carrés)."""
        return self.transform.res

    @property
    def bbox(self) -> Bbox:
        """Emprise du raster sous forme de `Bbox`."""
        rows, cols = self.shape
        t = self.transform
        return Bbox(t.x0, t.y0 - rows * t.res, t.x0 + cols * t.res, t.y0, self.crs)

    def nodata_fraction(self) -> float:
        """Part des pixels NaN (0 pour un raster entier ou non flottant)."""
        if not np.issubdtype(self.data.dtype, np.floating):
            return 0.0
        return float(np.isnan(self.data).mean())

    def cell_centers(self) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        """Grilles (X, Y) des centres de pixels, forme (rows, cols)."""
        rows, cols = self.shape
        rr, cc = np.meshgrid(np.arange(rows), np.arange(cols), indexing="ij")
        return self.transform.rc_to_xy(rr, cc)

    def sample(self, x: ArrayLike, y: ArrayLike) -> NDArray[np.float64]:
        """Interpolation bilinéaire (raster 2D). NaN hors emprise ou si un voisin est NaN."""
        if self.data.ndim != 2:
            raise ValueError("sample() n'accepte qu'un raster 2D")
        r, c = self.transform.xy_to_rc(x, y)
        r = np.atleast_1d(r)
        c = np.atleast_1d(c)
        rows, cols = self.shape
        out = np.full(r.shape, np.nan, dtype=np.float64)
        # On autorise le demi-pixel de bord en clampant sur la dernière cellule.
        inside = (r >= -0.5) & (r <= rows - 0.5) & (c >= -0.5) & (c <= cols - 0.5)
        if not inside.any():
            return out
        rc = np.clip(r[inside], 0, rows - 1)
        cc = np.clip(c[inside], 0, cols - 1)
        r0 = np.clip(np.floor(rc).astype(np.int64), 0, max(rows - 2, 0))
        c0 = np.clip(np.floor(cc).astype(np.int64), 0, max(cols - 2, 0))
        r1 = np.minimum(r0 + 1, rows - 1)
        c1 = np.minimum(c0 + 1, cols - 1)
        fr = rc - r0
        fc = cc - c0
        d = self.data.astype(np.float64, copy=False)
        v = (
            d[r0, c0] * (1 - fr) * (1 - fc)
            + d[r0, c1] * (1 - fr) * fc
            + d[r1, c0] * fr * (1 - fc)
            + d[r1, c1] * fr * fc
        )
        out[inside] = v
        return out

    def window(self, bbox: Bbox) -> Raster:
        """Sous-raster couvrant `bbox` (aligné sur la grille, pixels entiers inclus)."""
        t = self.transform
        rows, cols = self.shape
        c0 = max(int(np.floor((bbox.xmin - t.x0) / t.res)), 0)
        c1 = min(int(np.ceil((bbox.xmax - t.x0) / t.res)), cols)
        r0 = max(int(np.floor((t.y0 - bbox.ymax) / t.res)), 0)
        r1 = min(int(np.ceil((t.y0 - bbox.ymin) / t.res)), rows)
        if c1 <= c0 or r1 <= r0:
            raise ValueError("La fenêtre ne recoupe pas le raster")
        nt = GeoTransform(t.x0 + c0 * t.res, t.y0 - r0 * t.res, t.res)
        return Raster(self.data[r0:r1, c0:c1].copy(), nt, self.crs, self.provenance)
