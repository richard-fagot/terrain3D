"""Requêtes sur un maillage : altitude par intersection d'un rayon vertical (VTK OBBTree).

trimesh sait le faire mais exige `rtree` (dépendance non retenue) ; pyvista est déjà requis.
"""

from __future__ import annotations

import numpy as np
import pyvista as pv
from numpy.typing import ArrayLike, NDArray


def heights_at(
    vertices: ArrayLike, faces: ArrayLike, xy: ArrayLike, z_range: tuple[float, float] | None = None
) -> NDArray[np.float64]:
    """Altitude (même repère que `vertices`) du maillage en chaque (x, y) ; NaN si pas de surface.

    Si plusieurs intersections existent (objets empilés), la plus haute est retournée.
    """
    v = np.asarray(vertices, dtype=np.float64)
    f = np.asarray(faces, dtype=np.int64)
    pts = np.atleast_2d(np.asarray(xy, dtype=np.float64))
    lo, hi = z_range or (float(np.amin(v[:, 2])) - 10.0, float(np.amax(v[:, 2])) + 10.0)
    poly = pv.PolyData(v, np.column_stack([np.full(len(f), 3), f]).ravel())
    out = np.full(len(pts), np.nan)
    for i, (x, y) in enumerate(pts):
        hits, _ = poly.ray_trace([x, y, hi], [x, y, lo])
        if len(hits):
            out[i] = float(np.max(hits[:, 2]))
    return out
