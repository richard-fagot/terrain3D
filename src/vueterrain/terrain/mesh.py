"""Maillage d'un raster altimétrique en repère local, avec décimation adaptative.

Les sommets sont posés aux **centres de pixels** du raster (la valeur du raster y est exacte) ;
l'emprise du maillage est donc l'enveloppe des centres (`TerrainMesh.extent`). Pour un raster issu
de `acquire()` (ADR 0005) cette enveloppe vaut exactement `bbox.snap(res)`.

Décimation adaptative (ADR 0007) : TIN de Delaunay raffiné de façon gloutonne.
* tous les nœuds valides à moins de `near_radius` d'un point de vue sont conservés (pleine
  résolution, erreur verticale nulle aux nœuds) ;
* au-delà, la tolérance verticale croît linéairement de 0 à `max_error` sur `transition` mètres ;
* les nœuds NaN ne sont jamais des sommets et aucun triangle ne couvre un trou.
Une triangulation de Delaunay est conforme par construction : aucun trou ni raccord à gérer.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray
from scipy.spatial import Delaunay

from vueterrain.domain import Bbox, LocalFrame, Raster

SEED_STEP = 4  # pas (en nœuds) du maillage grossier initial
BLOCK = 3  # un seul sommet ajouté par bloc de BLOCK×BLOCK nœuds et par itération
MAX_ITER = 24


@dataclass(slots=True)
class TerrainMesh:
    """Maillage en coordonnées locales (float32). `faces` orientées vers le haut (+Z)."""

    vertices: NDArray[np.float32]
    faces: NDArray[np.int32]
    extent: Bbox  # emprise monde (enveloppe des centres de pixels)
    frame: LocalFrame
    stats: dict[str, float] = field(default_factory=dict)

    @property
    def n_vertices(self) -> int:
        return int(self.vertices.shape[0])

    @property
    def n_faces(self) -> int:
        return int(self.faces.shape[0])

    def uv(self, extent: Bbox | None = None) -> NDArray[np.float32]:
        """UV planaires : u = (x - xmin)/largeur, v = (y - ymin)/hauteur (v = 0 au sud)."""
        e = extent or self.extent
        x = self.vertices[:, 0].astype(np.float64) + self.frame.origin_x
        y = self.vertices[:, 1].astype(np.float64) + self.frame.origin_y
        u = np.clip((x - e.xmin) / e.width, 0.0, 1.0)
        v = np.clip((y - e.ymin) / e.height, 0.0, 1.0)
        return np.column_stack([u, v]).astype(np.float32)


def _grid_faces(valid: NDArray[np.bool_]) -> NDArray[np.int32]:
    """Triangulation régulière (2 triangles/cellule) ignorant les cellules avec un NaN."""
    rows, cols = valid.shape
    idx = np.arange(rows * cols, dtype=np.int64).reshape(rows, cols)
    cell_ok = valid[:-1, :-1] & valid[:-1, 1:] & valid[1:, :-1] & valid[1:, 1:]
    nw, ne, sw, se = (
        idx[:-1, :-1][cell_ok],
        idx[:-1, 1:][cell_ok],
        idx[1:, :-1][cell_ok],
        idx[1:, 1:][cell_ok],
    )
    # ligne 0 = nord : (nw, sw, se) et (nw, se, ne) sont anti-horaires vus du dessus
    f = np.concatenate([np.column_stack([nw, sw, se]), np.column_stack([nw, se, ne])])
    return f.astype(np.int32)


def _interp_error(
    tri: Delaunay,
    z_pts: NDArray[np.float64],
    q: NDArray[np.float64],
    zq: NDArray[np.float64],
) -> NDArray[np.float64]:
    """|z réel - z interpolé par le TIN| aux points `q` (inf hors enveloppe convexe)."""
    s = tri.find_simplex(q)
    err = np.full(len(q), np.inf)
    ok = s >= 0
    if ok.any():
        t = tri.transform[s[ok]]
        b2 = np.einsum("nij,nj->ni", t[:, :2, :], q[ok] - t[:, 2, :])
        bary = np.column_stack([b2, 1.0 - b2.sum(axis=1)])
        zi = np.einsum("ni,ni->n", z_pts[tri.simplices[s[ok]]], bary)
        err[ok] = np.abs(zq[ok] - zi)
    return err


def _triangle_valid(
    pts_rc: NDArray[np.float64], simplices: NDArray[np.int32], cell_ok: NDArray[np.bool_]
) -> NDArray[np.bool_]:
    """Rejette les triangles qui recouvrent des cellules contenant un NaN."""
    a, b, c = (pts_rc[simplices[:, i]] for i in range(3))
    cen = (a + b + c) / 3.0
    rows, cols = cell_ok.shape
    keep = np.ones(len(simplices), bool)
    for p in (cen, (cen + a) / 2, (cen + b) / 2, (cen + c) / 2):
        r = np.clip(np.floor(p[:, 0]).astype(np.int64), 0, rows - 1)
        k = np.clip(np.floor(p[:, 1]).astype(np.int64), 0, cols - 1)
        keep &= cell_ok[r, k]
    # un triangle élémentaire (arête <= racine de 2 cellules) aux sommets valides est toujours gardé
    ext = np.maximum(
        np.maximum(np.abs(a - b).max(axis=1), np.abs(b - c).max(axis=1)),
        np.abs(c - a).max(axis=1),
    )
    return keep | (ext <= 1.0 + 1e-9)


def build_terrain_mesh(
    raster: Raster,
    frame: LocalFrame,
    viewpoints_xy: Sequence[tuple[float, float]] = (),
    *,
    near_radius: float = 60.0,
    max_error: float = 0.50,
    transition: float | None = None,
    decimate: bool = True,
) -> TerrainMesh:
    """Maille `raster` (2D, nodata NaN) en coordonnées locales de `frame`.

    near_radius : rayon (m) de pleine résolution autour de chaque point de vue (L93).
    max_error : erreur verticale max (m) tolérée loin des points de vue.
    transition : largeur (m) de la rampe de tolérance 0 -> max_error (défaut = near_radius).
    decimate=False : grille régulière complète (2 triangles par cellule valide).
    Sans point de vue, aucune zone n'est protégée (décimation pilotée par `max_error` seul).
    """
    if raster.data.ndim != 2:
        raise ValueError("build_terrain_mesh attend un raster 2D")
    z = raster.data.astype(np.float64)
    rows, cols = z.shape
    if rows < 2 or cols < 2:
        raise ValueError("raster trop petit pour être maillé")
    valid = ~np.isnan(z)
    if valid.sum() < 3:
        raise ValueError("raster sans donnée valide")
    t = raster.transform
    ex, ey = raster.cell_centers()
    extent = Bbox(float(ex[0, 0]), float(ey[-1, 0]), float(ex[0, -1]), float(ey[0, 0]), raster.crs)
    n_valid_cells_full = int(
        (valid[:-1, :-1] & valid[:-1, 1:] & valid[1:, :-1] & valid[1:, 1:]).sum()
    )

    # sélection des nœuds
    if not decimate:
        keep = valid
        faces_full: NDArray[np.int32] | None = _grid_faces(valid)
    else:
        faces_full = None
        keep = _select_nodes(
            z,
            valid,
            ex,
            ey,
            viewpoints_xy,
            near_radius,
            max_error,
            near_radius if transition is None else transition,
            t.res,
        )
    # indices compacts
    flat_keep = np.flatnonzero(keep.ravel())
    remap = np.full(rows * cols, -1, np.int64)
    remap[flat_keep] = np.arange(len(flat_keep))
    rr, cc = np.divmod(flat_keep, cols)
    if faces_full is None:
        pts = np.column_stack([cc, -rr]).astype(np.float64)
        tri = Delaunay(pts)
        simp = tri.simplices.astype(np.int32)
        cell_ok = valid[:-1, :-1] & valid[:-1, 1:] & valid[1:, :-1] & valid[1:, 1:]
        if not cell_ok.all():
            simp = simp[
                _triangle_valid(np.column_stack([rr, cc]).astype(np.float64), simp, cell_ok)
            ]
        faces = simp
    else:
        faces = remap[faces_full].astype(np.int32)
    # orientation anti-horaire vue du dessus (x = col, y = -row)
    p = np.column_stack([cc, -rr]).astype(np.float64)
    a, b, c = (p[faces[:, i]] for i in range(3))
    area2 = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    faces = np.where((area2 < 0)[:, None], faces[:, ::-1], faces).astype(np.int32)
    faces = faces[np.abs(area2) > 1e-12]
    # sommets inutilisés (nœuds isolés près des trous) retirés
    used = np.zeros(len(flat_keep), bool)
    used[faces.ravel()] = True
    new_idx = np.cumsum(used) - 1
    faces = new_idx[faces].astype(np.int32)
    sel = flat_keep[used]
    vx = ex.ravel()[sel] - frame.origin_x
    vy = ey.ravel()[sel] - frame.origin_y
    vz = z.ravel()[sel] - frame.origin_z
    vertices = np.column_stack([vx, vy, vz]).astype(np.float32)

    stats = {
        "n_vertices": float(len(vertices)),
        "n_faces": float(len(faces)),
        "n_faces_full_resolution": float(2 * n_valid_cells_full),
        "resolution_m": float(t.res),
        "near_radius_m": float(near_radius) if viewpoints_xy else 0.0,
        "max_error_param_m": float(max_error) if decimate else 0.0,
    }
    return TerrainMesh(vertices, faces, extent, frame, stats)


def _select_nodes(
    z: NDArray[np.float64],
    valid: NDArray[np.bool_],
    ex: NDArray[np.float64],
    ey: NDArray[np.float64],
    viewpoints_xy: Sequence[tuple[float, float]],
    near_radius: float,
    max_error: float,
    transition: float,
    res: float,
) -> NDArray[np.bool_]:
    """Nœuds conservés : zone proche entière + raffinement glouton piloté par l'erreur."""
    rows, cols = z.shape
    if viewpoints_xy:
        d = np.full(z.shape, np.inf)
        for vx, vy in viewpoints_xy:
            d = np.minimum(d, np.hypot(ex - vx, ey - vy))
        tol = max_error * np.clip((d - near_radius) / max(transition, res), 0.0, 1.0)
    else:
        tol = np.full(z.shape, max_error)
    tol = np.maximum(tol, 1e-4)
    forced = valid & (tol <= 1e-4 + 1e-12)
    seeds = np.zeros(z.shape, bool)
    seeds[::SEED_STEP, ::SEED_STEP] = True
    seeds[-1, :] = True
    seeds[:, -1] = True
    seeds[::SEED_STEP, -1] = True
    seeds[-1, ::SEED_STEP] = True
    seeds[[0, 0, -1, -1], [0, -1, 0, -1]] = True
    keep = (seeds | forced) & valid
    # coins de l'enveloppe valide : garantit une enveloppe convexe qui recouvre les nœuds
    rr_all, cc_all = np.nonzero(valid)
    for cond in (rr_all + cc_all, rr_all - cc_all):
        for sel in (np.argmin(cond), np.argmax(cond)):
            keep[rr_all[sel], cc_all[sel]] = True
    kr, kc = np.nonzero(keep)
    pts = np.column_stack([kc, -kr]).astype(np.float64)
    tri = Delaunay(pts)
    z_pts = z[kr, kc]
    cr, cc = np.nonzero(valid & ~keep)
    for _ in range(MAX_ITER):
        q = np.column_stack([cc, -cr]).astype(np.float64)
        err = _interp_error(tri, z_pts, q, z[cr, cc])
        bad = err > tol[cr, cc]
        if not bad.any():
            break
        br, bc, be = cr[bad], cc[bad], err[bad]
        order = np.argsort(-np.minimum(be, 1e9), kind="stable")
        br, bc = br[order], bc[order]
        block = (br // BLOCK) * (cols // BLOCK + 1) + bc // BLOCK
        _, first = np.unique(block, return_index=True)
        nr, nc = br[first], bc[first]
        keep[nr, nc] = True
        kr, kc = np.nonzero(keep)
        pts = np.column_stack([kc, -kr]).astype(np.float64)
        tri = Delaunay(pts)
        z_pts = z[kr, kc]
        cr, cc = np.nonzero(valid & ~keep)
    return keep


def vertical_error(
    mesh: TerrainMesh,
    raster: Raster,
    viewpoints_xy: Sequence[tuple[float, float]] = (),
    near_radius: float = 0.0,
) -> dict[str, float]:
    """Erreur verticale du maillage vs raster aux centres de pixels valides (m).

    Retourne max global et max dans la zone proche (si des points de vue sont donnés).
    """
    ex, ey = raster.cell_centers()
    z = raster.data.astype(np.float64)
    ok = ~np.isnan(z)
    v = mesh.vertices.astype(np.float64)
    f = mesh.faces
    wx = v[:, 0] + mesh.frame.origin_x
    wy = v[:, 1] + mesh.frame.origin_y
    pts = np.column_stack([wx, wy])
    tri = Delaunay(pts)  # sert seulement à localiser ; on interpole dans les faces du maillage
    q = np.column_stack([ex[ok], ey[ok]])
    s = tri.find_simplex(q)
    # Delaunay des sommets finaux = maillage, sauf triangles écartés : on vérifie l'appartenance
    keyset = {tuple(sorted(t)) for t in f.tolist()}
    simp = tri.simplices[np.maximum(s, 0)]
    inmesh = np.array([tuple(sorted(t)) in keyset for t in simp.tolist()]) & (s >= 0)
    tt = tri.transform[np.maximum(s, 0)]
    b2 = np.einsum("nij,nj->ni", tt[:, :2, :], q - tt[:, 2, :])
    bary = np.column_stack([b2, 1.0 - b2.sum(axis=1)])
    zi = np.einsum("ni,ni->n", (v[:, 2] + mesh.frame.origin_z)[simp], bary)
    err = np.abs(z[ok] - zi)[inmesh]
    qq = q[inmesh]
    out = {
        "max_error_m": float(err.max()) if len(err) else 0.0,
        "rms_error_m": float(np.sqrt((err**2).mean())) if len(err) else 0.0,
        "checked_nodes": float(len(err)),
    }
    if viewpoints_xy and near_radius > 0:
        d = np.min([np.hypot(qq[:, 0] - x, qq[:, 1] - y) for x, y in viewpoints_xy], axis=0)
        near = d <= near_radius
        out["max_error_near_m"] = float(err[near].max()) if near.any() else 0.0
    return out
