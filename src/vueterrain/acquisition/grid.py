"""Grilles alignées (grille native IGN) et tuilage.

Grille native des produits altimétriques IGN : centres de pixel sur les multiples de `res`,
donc bords en (n + 1/2)·res dans les deux axes (cf. `grid_alignment` de sources.json :
minx = round(x/res)·res − res/2, maxy = round(y/res)·res + res/2). Pour l'ortho, les bords sont
sur les multiples de `res` (offset 0, identique à `Bbox.snap`).

Les indices entiers (ix0, iy1) évitent toute dérive flottante lors du tuilage.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from vueterrain.domain import Bbox, GeoTransform, Raster

_EPS = 1e-6


@dataclass(frozen=True, slots=True)
class Tile:
    """Tuile d'une grille : position, dimensions et emprise monde (xmin, ymin, xmax, ymax)."""

    row0: int
    col0: int
    rows: int
    cols: int
    bbox: tuple[float, float, float, float]  # xmin, ymin, xmax, ymax


@dataclass(frozen=True, slots=True)
class Grid:
    """Grille régulière : bord ouest = (ix0 + offset)·res, bord nord = (iy1 + offset)·res."""

    ix0: int
    iy1: int
    cols: int
    rows: int
    res: float
    offset: float  # 0.5 = grille native IGN altimétrique, 0 = multiples de res

    @property
    def x0(self) -> float:
        """Bord ouest de la grille, en mètres Lambert-93."""
        return round((self.ix0 + self.offset) * self.res, 6)

    @property
    def y0(self) -> float:
        """Bord nord de la grille, en mètres Lambert-93."""
        return round((self.iy1 + self.offset) * self.res, 6)

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        """Emprise de la grille (xmin, ymin, xmax, ymax)."""
        return (
            self.x0,
            round(self.y0 - self.rows * self.res, 6),
            round(self.x0 + self.cols * self.res, 6),
            self.y0,
        )

    @property
    def bbox(self) -> Bbox:
        """Emprise de la grille sous forme de `Bbox`."""
        return Bbox(*self.bounds)

    @property
    def transform(self) -> GeoTransform:
        """Géotransformation de la grille."""
        return GeoTransform(self.x0, self.y0, self.res)

    @property
    def shape(self) -> tuple[int, int]:
        """Forme de la grille (lignes, colonnes)."""
        return (self.rows, self.cols)

    def tiles(self, max_px: int) -> Iterator[Tile]:
        """Découpe en tuiles de côté ≤ `max_px` ; bords calculés depuis les indices entiers."""
        for r0 in range(0, self.rows, max_px):
            h = min(max_px, self.rows - r0)
            for c0 in range(0, self.cols, max_px):
                w = min(max_px, self.cols - c0)
                xmin = round((self.ix0 + c0 + self.offset) * self.res, 6)
                xmax = round((self.ix0 + c0 + w + self.offset) * self.res, 6)
                ymax = round((self.iy1 - r0 + self.offset) * self.res, 6)
                ymin = round((self.iy1 - r0 - h + self.offset) * self.res, 6)
                yield Tile(r0, c0, h, w, (xmin, ymin, xmax, ymax))

    def n_tiles(self, max_px: int) -> int:
        """Nombre de tuiles produites par `tiles(max_px)`."""
        return math.ceil(self.rows / max_px) * math.ceil(self.cols / max_px)


def make_grid(bbox: Bbox, res: float, offset: float = 0.5) -> Grid:
    """Plus petite grille alignée contenant `bbox.snap(res)` (donc `bbox`).

    offset = 0 : exactement `bbox.snap(res)`. offset = 0.5 (grille native IGN) : même emprise
    étendue d'un demi-pixel de chaque côté (+1 pixel par axe), car les bords natifs sont
    décalés de res/2 par rapport aux multiples de res (voir ADR 0005).
    """
    if res <= 0:
        raise ValueError("résolution <= 0")
    k0x = math.floor(bbox.xmin / res + _EPS)
    k1x = math.ceil(bbox.xmax / res - _EPS)
    k0y = math.floor(bbox.ymin / res + _EPS)
    k1y = math.ceil(bbox.ymax / res - _EPS)
    if offset == 0:
        return Grid(k0x, k1y, k1x - k0x, k1y - k0y, res, 0.0)
    if offset != 0.5:
        raise ValueError("offset doit valoir 0 ou 0.5")
    # bords natifs (n + 1/2)·res : un cran de moins à l'ouest/sud, inchangé au nord/est
    return Grid(k0x - 1, k1y, k1x - (k0x - 1), k1y - (k0y - 1), res, 0.5)


def resample_bilinear(
    src: Raster, grid: Grid, mask: NDArray[np.bool_] | None = None, chunk: int = 1_000_000
) -> NDArray[np.float32]:
    """Rééchantillonne `src` (bilinéaire, NaN si un voisin est NaN) sur les centres de `grid`.

    `mask` (bool, forme de la grille) : ne calcule que ces pixels ; les autres valent NaN.
    """
    out = np.full(grid.shape, np.nan, dtype=np.float32)
    rr, cc = np.nonzero(mask) if mask is not None else np.indices(grid.shape).reshape(2, -1)
    t = grid.transform
    for i in range(0, rr.size, chunk):
        r, c = rr[i : i + chunk], cc[i : i + chunk]
        x, y = t.rc_to_xy(r, c)
        out[r, c] = src.sample(x, y).astype(np.float32)
    return out


def place(dest: NDArray[np.generic], tile: Tile, data: NDArray[np.generic]) -> None:
    """Recopie `data` dans `dest` à l'emplacement de la tuile `tile`."""
    dest[tile.row0 : tile.row0 + tile.rows, tile.col0 : tile.col0 + tile.cols] = data


def subdivide(grid: Grid, f: int) -> Grid:
    """Grille `f` fois plus fine, dont chaque bloc f×f recouvre exactement un pixel de `grid`."""
    if f < 1:
        raise ValueError("facteur < 1")
    if f == 1:
        return grid
    if grid.offset == 0.5 and f % 2 == 1:
        ix0, iy1, off = grid.ix0 * f + (f - 1) // 2, grid.iy1 * f + (f - 1) // 2, 0.5
    elif grid.offset == 0.5:
        ix0, iy1, off = grid.ix0 * f + f // 2, grid.iy1 * f + f // 2, 0.0
    else:
        ix0, iy1, off = grid.ix0 * f, grid.iy1 * f, 0.0
    return Grid(ix0, iy1, grid.cols * f, grid.rows * f, grid.res / f, off)


def reduce_max(a: NDArray[np.float32], f: int) -> NDArray[np.float32]:
    """Agrégation par maximum de blocs f×f (NaN ignorés ; bloc entièrement NaN -> NaN)."""
    r, c = a.shape
    if r % f or c % f:
        raise ValueError("forme non multiple de f")
    filled = np.where(np.isnan(a), -np.inf, a).reshape(r // f, f, c // f, f)
    out = filled.max(axis=(1, 3))
    out[~np.isfinite(out)] = np.nan
    return out.astype(np.float32)
