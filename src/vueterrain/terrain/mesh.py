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

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage
from scipy.spatial import Delaunay

from vueterrain.domain import Bbox, LocalFrame, Raster

SEED_STEP = 4  # pas (en nœuds) du maillage grossier initial
BLOCK = 3  # un seul sommet ajouté par bloc de BLOCK×BLOCK nœuds et par itération
MAX_ITER = 24
MAX_REPAIR = 8  # passes de réparation autour des NaN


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
        """Nombre de sommets."""
        return int(self.vertices.shape[0])

    @property
    def n_faces(self) -> int:
        """Nombre de triangles."""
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
    """Triangulation régulière (2 triangles/cellule) ; un triangle est gardé si ses 3 sommets
    sont valides (une cellule à 1 NaN garde donc 1 triangle sur 2 au lieu de 0)."""
    rows, cols = valid.shape
    idx = np.arange(rows * cols, dtype=np.int64).reshape(rows, cols)
    nw, ne = idx[:-1, :-1].ravel(), idx[:-1, 1:].ravel()
    sw, se = idx[1:, :-1].ravel(), idx[1:, 1:].ravel()
    v = valid.ravel()
    # ligne 0 = nord : (nw, sw, se) et (nw, se, ne) sont anti-horaires vus du dessus
    t1 = np.column_stack([nw, sw, se])[v[nw] & v[sw] & v[se]]
    t2 = np.column_stack([nw, se, ne])[v[nw] & v[se] & v[ne]]
    return np.concatenate([t1, t2]).astype(np.int32)


def _rasterize(
    rc: NDArray[np.int64], budget: int = 3_000_000
) -> Iterator[tuple[NDArray[np.int64], NDArray[np.int64], NDArray[np.int64], NDArray[np.float64]]]:
    """Localise les nœuds de la grille dans des triangles (coordonnées entières (ligne, col)).

    `rc` : (N, 3, 2). Produit par paquets (indice de triangle, ligne, colonne, barycentriques
    (n, 3)) pour tous les nœuds contenus (bords inclus) dans chaque triangle.
    """
    r_lo, c_lo = rc[:, :, 0].min(axis=1), rc[:, :, 1].min(axis=1)
    ext = np.maximum(rc[:, :, 0].max(axis=1) - r_lo, rc[:, :, 1].max(axis=1) - c_lo) + 1
    cls = np.ceil(np.log2(np.maximum(ext, 1))).astype(int)
    for k in np.unique(cls):
        idx = np.flatnonzero(cls == k)
        b = 1 << int(k)
        dr, dc = (a.ravel() for a in np.meshgrid(np.arange(b), np.arange(b), indexing="ij"))
        per = max(1, budget // (b * b))
        for s0 in range(0, len(idx), per):
            ii = idx[s0 : s0 + per]
            r = r_lo[ii, None] + dr[None, :]
            c = c_lo[ii, None] + dc[None, :]
            ay, ax = rc[ii, 0, 0, None], rc[ii, 0, 1, None]
            by, bx = rc[ii, 1, 0, None], rc[ii, 1, 1, None]
            cy, cx = rc[ii, 2, 0, None], rc[ii, 2, 1, None]
            det = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            with np.errstate(divide="ignore", invalid="ignore"):
                l1 = ((by - cy) * (c - cx) + (cx - bx) * (r - cy)) / det
                l2 = ((cy - ay) * (c - cx) + (ax - cx) * (r - cy)) / det
            l3 = 1.0 - l1 - l2
            eps = 1e-9
            ok = (l1 >= -eps) & (l2 >= -eps) & (l3 >= -eps)
            ti = np.broadcast_to(ii[:, None], r.shape)[ok]
            yield ti, r[ok], c[ok], np.column_stack([l1[ok], l2[ok], l3[ok]])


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
    full = _grid_faces(valid)
    fixable = np.zeros(rows * cols, bool)
    fixable[full.ravel()] = True  # nœuds couverts par au moins un triangle élémentaire valide
    fixable = fixable.reshape(rows, cols)

    if not decimate:
        keep = valid
        faces: NDArray[np.int32] = full
        flat_keep = np.flatnonzero(keep.ravel())
        rr, cc = np.divmod(flat_keep, cols)
        remap = np.full(rows * cols, -1, np.int64)
        remap[flat_keep] = np.arange(len(flat_keep))
        faces = remap[full].astype(np.int32)
    else:
        nan_mask = ~valid
        args = (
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
        keep = _select_nodes(*args)
        if nan_mask.any():  # les voisins valides d'un NaN sont des sommets
            keep |= ndimage.binary_dilation(nan_mask, np.ones((3, 3), bool)) & valid
            keep = _select_nodes(*args, init=keep)
        for _ in range(MAX_REPAIR):
            flat_keep = np.flatnonzero(keep.ravel())
            rr, cc = np.divmod(flat_keep, cols)
            tri = Delaunay(np.column_stack([cc, -rr]).astype(np.float64))
            faces = tri.simplices.astype(np.int32)
            if not nan_mask.any():
                break
            rc = np.stack([rr[faces], cc[faces]], axis=-1)
            bad = np.zeros(len(faces), bool)
            covered = np.zeros((rows, cols), bool)
            for ti, ri, ci, _w in _rasterize(rc):
                nan_hit = nan_mask[ri, ci]
                bad[ti[nan_hit]] = True
            faces = faces[~bad]
            rc = rc[~bad]
            for _ti, ri, ci, _w in _rasterize(rc):
                covered[ri, ci] = True
            lost = valid & fixable & ~covered
            if not lost.any():
                break
            keep |= ndimage.binary_dilation(lost, np.ones((3, 3), bool)) & valid
            keep = _select_nodes(*args, init=keep)  # reprend le raffinement d'erreur
        else:  # pragma: no cover - garde-fou : repli sur la grille complète
            keep = valid
            flat_keep = np.flatnonzero(keep.ravel())
            rr, cc = np.divmod(flat_keep, cols)
            remap = np.full(rows * cols, -1, np.int64)
            remap[flat_keep] = np.arange(len(flat_keep))
            faces = remap[full].astype(np.int32)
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
        "n_faces_full_resolution": float(len(full)),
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
    init: NDArray[np.bool_] | None = None,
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
    if init is not None:
        keep |= init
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
    """Erreur verticale EXACTE du maillage vs raster, à tous les nœuds valides (m).

    Chaque nœud de la grille est localisé dans les triangles du maillage lui-même (barycentriques
    vectorisés sur la boîte englobante de chaque triangle). Retourne : max/rms, `checked_nodes`
    (nœuds valides couverts), `valid_nodes`, `uncovered_valid_nodes`, `nan_nodes_covered` (nœuds
    NaN recouverts par un triangle, doit valoir 0) et, si des points de vue sont donnés,
    `max_error_near_m` dans le rayon `near_radius`.
    """
    z = raster.data.astype(np.float64)
    rows, cols = z.shape
    valid = ~np.isnan(z)
    ex, ey = raster.cell_centers()
    v = mesh.vertices.astype(np.float64)
    col = np.rint((v[:, 0] + mesh.frame.origin_x - ex[0, 0]) / raster.res).astype(np.int64)
    row = np.rint((ey[0, 0] - (v[:, 1] + mesh.frame.origin_y)) / raster.res).astype(np.int64)
    vz = v[:, 2] + mesh.frame.origin_z
    rc = np.stack([row[mesh.faces], col[mesh.faces]], axis=-1)
    err = np.full((rows, cols), np.nan)
    nan_cov = 0
    for ti, r, c, w in _rasterize(rc):
        zi = np.einsum("ni,ni->n", vz[mesh.faces[ti]], w)
        ok = valid[r, c]
        nan_cov += int((~ok).sum())
        e = np.abs(z[r[ok], c[ok]] - zi[ok])
        err[r[ok], c[ok]] = np.fmax(err[r[ok], c[ok]], e)
    cov = ~np.isnan(err)
    e_all = err[cov]
    out = {
        "max_error_m": float(e_all.max()) if e_all.size else 0.0,
        "rms_error_m": float(np.sqrt((e_all**2).mean())) if e_all.size else 0.0,
        "checked_nodes": float(cov.sum()),
        "valid_nodes": float(valid.sum()),
        "uncovered_valid_nodes": float((valid & ~cov).sum()),
        "nan_nodes_covered": float(nan_cov),
    }
    if viewpoints_xy and near_radius > 0:
        d = np.full(z.shape, np.inf)
        for x, y in viewpoints_xy:
            d = np.minimum(d, np.hypot(ex - x, ey - y))
        near = cov & (d <= near_radius)
        out["max_error_near_m"] = float(err[near].max()) if near.any() else 0.0
    return out
