"""Générateurs de terrains synthétiques conformes au domaine (tests uniquement, sans I/O).

Toutes les fonctions renvoient des `Raster` float32 nord-en-haut (ligne 0 = nord) ou des
`TerrainScene` complètes. Les coordonnées sont des mètres « monde » arbitraires
(le domaine ne suppose rien d'autre qu'un CRS projeté métrique).
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
from numpy.typing import NDArray

from vueterrain.domain import Bbox, GeoTransform, LocalFrame, Raster, TerrainScene

HeightFn = Callable[[NDArray[np.float64], NDArray[np.float64]], NDArray[np.float64]]


def raster_from_function(bbox: Bbox, res: float, fn: HeightFn) -> Raster:
    """Raster couvrant `bbox` au pas `res`, valeur = fn(X, Y) aux centres de pixels."""
    cols = int(round(bbox.width / res))
    rows = int(round(bbox.height / res))
    r = Raster(np.zeros((rows, cols), np.float32), GeoTransform(bbox.xmin, bbox.ymax, res))
    X, Y = r.cell_centers()
    r.data[:] = fn(X, Y).astype(np.float32)
    return r


def flat(bbox: Bbox, res: float, z: float = 0.0) -> Raster:
    """Plan horizontal d'altitude `z`."""
    return raster_from_function(bbox, res, lambda X, Y: np.full_like(X, z))


def gaussian_hill_fn(
    cx: float, cy: float, height: float, sigma: float, base_z: float = 0.0
) -> HeightFn:
    def fn(X: NDArray[np.float64], Y: NDArray[np.float64]) -> NDArray[np.float64]:
        r2 = (X - cx) ** 2 + (Y - cy) ** 2
        return np.asarray(base_z + height * np.exp(-r2 / (2.0 * sigma**2)), dtype=np.float64)

    return fn


def gaussian_hill(
    bbox: Bbox, res: float, cx: float, cy: float, height: float, sigma: float, base_z: float = 0.0
) -> Raster:
    """Plan `base_z` + colline gaussienne de sommet (cx, cy, base_z + height)."""
    return raster_from_function(bbox, res, gaussian_hill_fn(cx, cy, height, sigma, base_z))


def cone_fn(
    cx: float, cy: float, height: float, base_radius: float, base_z: float = 0.0
) -> HeightFn:
    def fn(X: NDArray[np.float64], Y: NDArray[np.float64]) -> NDArray[np.float64]:
        r = np.hypot(X - cx, Y - cy)
        return np.asarray(base_z + height * np.clip(1.0 - r / base_radius, 0.0, None))

    return fn


def cone(
    bbox: Bbox,
    res: float,
    cx: float,
    cy: float,
    height: float,
    base_radius: float,
    base_z: float = 0.0,
) -> Raster:
    """Plan `base_z` + cône de révolution (sommet en (cx, cy), rayon de base `base_radius`)."""
    return raster_from_function(bbox, res, cone_fn(cx, cy, height, base_radius, base_z))


def cone_at_distance(
    distance_m: float,
    azimuth_deg: float,
    height: float,
    base_radius: float,
    res: float,
    origin: tuple[float, float] = (0.0, 0.0),
    margin_m: float = 1000.0,
) -> tuple[Raster, tuple[float, float]]:
    """Cône dont le sommet est à `distance_m` de `origin` dans la direction `azimuth_deg`.

    Le raster couvre l'origine et le cône (+ marge), et le sommet tombe exactement sur un
    centre de pixel (pas de lissage bilinéaire du pic). Retourne (raster, (cx, cy)).
    """
    a = np.radians(azimuth_deg)
    ox, oy = origin
    cx = ox + distance_m * float(np.sin(a))
    cy = oy + distance_m * float(np.cos(a))
    ext = base_radius + margin_m
    # Un centre de pixel exactement sur (cx, cy) : xmin = cx - (k + 1/2)·res, etc.
    xmin = cx - (np.ceil((cx - (min(ox, cx) - ext)) / res) + 0.5) * res
    ymax = cy + (np.ceil(((max(oy, cy) + ext) - cy) / res) + 0.5) * res
    cols = int(np.ceil(((max(ox, cx) + ext) - xmin) / res))
    rows = int(np.ceil((ymax - (min(oy, cy) - ext)) / res))
    bbox = Bbox(float(xmin), float(ymax - rows * res), float(xmin + cols * res), float(ymax))
    return cone(bbox, res, cx, cy, height, base_radius), (cx, cy)


def make_scene(
    dtm: Raster,
    dsm: Raster | None = None,
    far_dem: Raster | None = None,
    ortho: Raster | None = None,
) -> TerrainScene:
    """Scène conforme au domaine ; `dsm` = `dtm` (sol nu) si None."""
    if dsm is None:
        dsm = Raster(dtm.data.copy(), dtm.transform, dtm.crs)
    bbox = dtm.bbox
    return TerrainScene(
        bbox=bbox,
        dtm=dtm,
        dsm=dsm,
        frame=LocalFrame.from_bbox(bbox),
        far_dem=far_dem,
        ortho=ortho,
    )


def flat_scene(half_size: float = 100.0, res: float = 0.5, z: float = 0.0) -> TerrainScene:
    """Plan horizontal carré centré sur (0, 0)."""
    return make_scene(flat(Bbox.around(0.0, 0.0, half_size), res, z))


def add_block(
    raster: Raster, xmin: float, ymin: float, xmax: float, ymax: float, dz: float
) -> None:
    """Ajoute `dz` (sursol, ex. haie) dans un rectangle, en place."""
    X, Y = raster.cell_centers()
    m = (xmin <= X) & (xmax >= X) & (ymin <= Y) & (ymax >= Y)
    raster.data[m] += np.float32(dz)
