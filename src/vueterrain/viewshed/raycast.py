"""Intersections analytiques rayon/objet (boîte orientée, cylindre vertical), vectorisées.

Toutes les coordonnées sont RELATIVES À L'ŒIL (origine des rayons = 0) pour garder la
précision float64 malgré les grandes coordonnées Lambert-93. Les directions sont unitaires,
donc le paramètre t retourné est la distance euclidienne œil -> point (comparable à
`PanoramaBuffers.depth`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from vueterrain.domain import ObjectShape, PanoramaSpec, SceneObject

F64 = NDArray[np.float64]


def directions(az_deg: F64, el_deg: F64) -> tuple[F64, F64, F64]:
    """Directions unitaires (dx, dy, dz) pour une grille az (cols,) x el (rows,) -> (rows, cols)."""
    a = np.radians(az_deg)[None, :]
    e = np.radians(el_deg)[:, None]
    ce = np.cos(e)
    return ce * np.sin(a), ce * np.cos(a), np.broadcast_to(np.sin(e), (e.shape[0], a.shape[1]))


def intersect_box(
    dx: F64,
    dy: F64,
    dz: F64,
    center: tuple[float, float],
    half: tuple[float, float],
    z_range: tuple[float, float],
    rotation_deg: float,
) -> tuple[F64, NDArray[np.int8]]:
    """Méthode des dalles. Retourne (t, axe de la face d'entrée 0=x,1=y,2=z ; -1 sans impact).

    `center` relatif à l'œil ; `rotation_deg` horaire (convention `SceneObject`).
    """
    th = -math.radians(rotation_deg)  # local -> monde : rotation trigonométrique th
    c, s = math.cos(th), math.sin(th)
    # monde -> local : R(th)^T
    ox, oy = -center[0], -center[1]
    lox, loy = c * ox + s * oy, -s * ox + c * oy
    ldx, ldy = c * dx + s * dy, -s * dx + c * dy
    tmin = np.full(dx.shape, -np.inf)
    tmax = np.full(dx.shape, np.inf)
    axis = np.zeros(dx.shape, np.int8)
    with np.errstate(divide="ignore", invalid="ignore"):
        for k, (o, d, lo, hi) in enumerate(
            (
                (lox, ldx, -half[0], half[0]),
                (loy, ldy, -half[1], half[1]),
                (0.0, dz, z_range[0], z_range[1]),
            )
        ):
            t1 = (lo - o) / d
            t2 = (hi - o) / d
            near = np.minimum(t1, t2)
            far = np.maximum(t1, t2)
            # d == 0 : dans la dalle -> (-inf, inf), sinon (nan) -> pas d'impact
            par = d == 0
            inside = (o >= lo) & (o <= hi)
            near = np.where(par, np.where(inside, -np.inf, np.inf), near)
            far = np.where(par, np.where(inside, np.inf, -np.inf), far)
            upd = near > tmin
            axis = np.where(upd, np.int8(k), axis)
            tmin = np.maximum(tmin, near)
            tmax = np.minimum(tmax, far)
    hit = (tmin <= tmax) & (tmax > 0)
    t = np.where(hit, np.maximum(tmin, 0.0), np.inf)
    return t, np.where(hit, axis, np.int8(-1)).astype(np.int8)


def intersect_cylinder(
    dx: F64,
    dy: F64,
    dz: F64,
    center: tuple[float, float],
    radius: float,
    z_range: tuple[float, float],
) -> tuple[F64, NDArray[np.int8]]:
    """Cylindre vertical plein. Retourne (t, 0 = flanc, 2 = disque ; -1 sans impact)."""
    ox, oy = -center[0], -center[1]
    z0, z1 = z_range
    a = dx * dx + dy * dy
    b = 2.0 * (ox * dx + oy * dy)
    cc = ox * ox + oy * oy - radius * radius
    t = np.full(dx.shape, np.inf)
    kind = np.full(dx.shape, -1, np.int8)
    with np.errstate(divide="ignore", invalid="ignore"):
        disc = b * b - 4.0 * a * cc
        sq = np.sqrt(np.where(disc >= 0, disc, np.nan))
        for ts in ((-b - sq) / (2 * a), (-b + sq) / (2 * a)):
            z = ts * dz
            ok = (ts > 0) & (z >= z0) & (z <= z1) & (ts < t)
            t = np.where(ok, ts, t)
            kind = np.where(ok, np.int8(0), kind)
        for zc in (z0, z1):
            tc = zc / dz
            px, py = tc * dx - center[0], tc * dy - center[1]
            ok = (tc > 0) & (px * px + py * py <= radius * radius) & (tc < t)
            t = np.where(ok, tc, t)
            kind = np.where(ok, np.int8(2), kind)
    if cc <= 0 and z0 <= 0 <= z1:  # œil à l'intérieur
        t[:] = 0.0
        kind[:] = 0
    return t, kind


@dataclass(frozen=True, slots=True)
class PixelWindow:
    """Fenêtre de pixels (lignes contiguës, colonnes éventuellement à cheval sur 0/360)."""

    rows: NDArray[np.int64]
    cols: NDArray[np.int64]

    @property
    def empty(self) -> bool:
        """Vrai si la fenêtre ne contient aucun pixel."""
        return self.rows.size == 0 or self.cols.size == 0


def footprint_rel(obj: SceneObject, eye_xy: tuple[float, float]) -> F64:
    """Polygone d'emprise (N, 2) relatif à l'œil (cylindre : 32-gone circonscrit)."""
    poly = obj.footprint_xy(n_cyl=32)
    if obj.shape is ObjectShape.CYLINDER:
        c = np.array([obj.x, obj.y])
        poly = c + (poly - c) / math.cos(math.pi / 32)
    return np.asarray(poly - np.array(eye_xy), dtype=np.float64)


def _point_polygon_distance(poly: F64) -> float:
    """Distance de l'origine au polygone convexe `poly` (0 si l'origine est dedans)."""
    p0 = poly
    p1 = np.roll(poly, -1, axis=0)
    e = p1 - p0
    cross = e[:, 0] * (-p0[:, 1]) - e[:, 1] * (-p0[:, 0])
    if np.all(cross >= 0) or np.all(cross <= 0):
        return 0.0
    tt = np.clip(-(p0 * e).sum(1) / np.maximum((e * e).sum(1), 1e-12), 0.0, 1.0)
    proj = p0 + tt[:, None] * e
    return float(np.sqrt((proj**2).sum(1)).min())


def is_full_turn(spec: PanoramaSpec) -> bool:
    """Panorama sur un tour complet (`az_span_deg >= 360`).

    Ne pas tester `width * az_res_deg` : avec un pas qui ne divise pas 360° (ex. 0,13° ->
    2769 colonnes = 359,97°), un vrai tour complet passerait pour un cadrage partiel.
    """
    return spec.az_span_deg >= 360.0 - 1e-9


def arc_columns(a0: float, a1: float, spec: PanoramaSpec) -> NDArray[np.int64]:
    """Colonnes (conservatif, ±1) de `spec` couvrant l'arc horaire d'azimuts [a0, a1].

    `a0` quelconque (ex. sortie d'atan2 dans [−180, 180]) et `a1 − a0 < 360`. Le décalage
    à l'origine du cadrage est pris modulo 360° (et non modulo la largeur du panorama) :
    exact pour un cadrage partiel dont la largeur ne divise pas 360°, passage par le nord
    et arc à cheval sur un bord du cadrage compris. Colonnes dans l'ordre de l'arc.
    """
    res = spec.az_res_deg
    c0 = float(np.mod(a0 - spec.az_start_deg, 360.0)) / res - 0.5
    c1 = c0 + (a1 - a0) / res
    u = np.arange(math.floor(c0) - 1, math.ceil(c1) + 2, dtype=np.int64)
    if is_full_turn(spec):  # tour complet : repliement sur la largeur
        cu = np.mod(u, spec.width)
    else:  # cadrage partiel : colonne = décalage angulaire modulo 360°, hors cadre écarté
        cu = np.floor(np.mod((u + 0.5) * res, 360.0) / res).astype(np.int64)
        cu = cu[(cu >= 0) & (cu < spec.width)]
    # sans doublon, dans l'ordre de l'arc (fenêtre contiguë à l'écran pour le contour)
    _, first = np.unique(cu, return_index=True)
    return cu[np.sort(first)].astype(np.int64)


def object_window(
    obj: SceneObject, eye: tuple[float, float, float], spec: PanoramaSpec
) -> PixelWindow:
    """Pixels pouvant être couverts par l'objet (conservatif).

    Azimut : sommets de l'emprise (exact pour un polygone convexe), gère le passage 0/360.
    Élévation : bornée via la distance horizontale minimale à l'emprise (le bord supérieur
    d'une face « bombe » vers le haut entre deux coins, d'où ce calcul plutôt que les coins).
    """
    if obj.base_z is None:
        raise ValueError(f"Objet {obj.id}: base_z non renseigné")
    poly = footprint_rel(obj, (eye[0], eye[1]))
    dmin = _point_polygon_distance(poly)
    z0, z1 = obj.base_z - eye[2], obj.base_z + obj.height - eye[2]
    all_rows = np.arange(spec.height, dtype=np.int64)
    all_cols = np.arange(spec.width, dtype=np.int64)
    if dmin <= 1e-6:
        return PixelWindow(all_rows, all_cols)
    el_hi = math.degrees(math.atan2(z1, dmin))
    el_lo = math.degrees(math.atan2(z0, dmin))
    dmax = float(np.sqrt((poly**2).sum(1)).max())
    el_hi = max(el_hi, math.degrees(math.atan2(z1, dmax)))
    el_lo = min(el_lo, math.degrees(math.atan2(z0, dmax)))
    r_hi, _ = spec.angle_to_pixel(0.0, el_hi)
    r_lo, _ = spec.angle_to_pixel(0.0, el_lo)
    r0 = max(int(math.floor(float(r_hi))), 0)
    r1 = min(int(math.ceil(float(r_lo))), spec.height - 1)
    az = np.degrees(np.arctan2(poly[:, 0], poly[:, 1]))
    az_c = math.degrees(math.atan2(poly[:, 0].mean(), poly[:, 1].mean()))
    rel = np.mod(az - az_c + 180.0, 360.0) - 180.0
    a0, a1 = az_c + float(np.min(rel)), az_c + float(np.max(rel))
    cols = all_cols if a1 - a0 >= 360.0 - 2 * spec.az_res_deg else arc_columns(a0, a1, spec)
    if r1 < r0:
        return PixelWindow(np.zeros(0, np.int64), cols)
    return PixelWindow(np.arange(r0, r1 + 1, dtype=np.int64), cols)


def intersect_object(
    obj: SceneObject,
    eye: tuple[float, float, float],
    spec: PanoramaSpec,
    window: PixelWindow,
) -> tuple[F64, F64, F64, F64]:
    """Lance les rayons de la fenêtre sur l'objet.

    Retourne (t, nx, ny, nz) de forme (len(rows), len(cols)) : t = +inf sans impact, n =
    normale de la face touchée (monde).
    """
    if obj.base_z is None:
        raise ValueError(f"Objet {obj.id}: base_z non renseigné")
    az = spec.azimuths()[window.cols]
    el = spec.elevations()[window.rows]
    dx, dy, dz = directions(az, el)
    center = (obj.x - eye[0], obj.y - eye[1])
    zr = (obj.base_z - eye[2], obj.base_z + obj.height - eye[2])
    if obj.shape is ObjectShape.CYLINDER:
        t, kind = intersect_cylinder(dx, dy, dz, center, obj.radius, zr)
        tf = np.where(np.isfinite(t), t, 0.0)
        px, py = tf * dx - center[0], tf * dy - center[1]
        nrm = np.hypot(px, py)
        nrm = np.where(nrm > 0, nrm, 1.0)
        side = kind == 0
        nx = np.where(side, px / nrm, 0.0)
        ny = np.where(side, py / nrm, 0.0)
        nz = np.where(kind == 2, -np.sign(dz), 0.0)
        return t, nx, ny, nz
    # BOX et MESH (boîte englobante en attendant le rendu de maillage)
    t, axis = intersect_box(
        dx, dy, dz, center, (obj.width / 2, obj.depth / 2), zr, obj.rotation_deg
    )
    th = -math.radians(obj.rotation_deg)
    ux = (math.cos(th), math.sin(th))  # axe X local en monde
    uy = (-math.sin(th), math.cos(th))
    # la normale s'oppose à la direction du rayon
    sx = -np.sign(dx * ux[0] + dy * ux[1])
    sy = -np.sign(dx * uy[0] + dy * uy[1])
    nx = np.where(axis == 0, sx * ux[0], np.where(axis == 1, sy * uy[0], 0.0))
    ny = np.where(axis == 0, sx * ux[1], np.where(axis == 1, sy * uy[1], 0.0))
    nz = np.where(axis == 2, -np.sign(dz), 0.0)
    return t, nx, ny, nz
