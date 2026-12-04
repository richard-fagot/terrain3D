"""Profil d'horizon lointain par lancer de rayons sur un DEM (courbure + réfraction).

Pour chaque azimut (pas `az_step_deg`, rayon i à l'azimut i·pas), on échantillonne le DEM
(bilinéaire) à des distances croissantes (`ray_distances`) et on retient l'élévation
angulaire maximale :

    el(d) = atan((h(d) - d²(1-k)/(2R) - z_oeil) / d)

Vectorisé numpy par paquets d'azimuts (mémoire bornée).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from numpy.typing import ArrayLike, NDArray

from vueterrain.domain import (
    EARTH_RADIUS_M,
    REFRACTION_K,
    Bbox,
    HorizonProfile,
    Raster,
    Viewpoint,
)
from vueterrain.horizon.sampling import GridSampler, curvature_drop, ray_distances

NO_DATA_ELEVATION_DEG = -90.0  # azimut sans aucun échantillon valide


def eye_altitude(dem: Raster | GridSampler, viewpoint: Viewpoint) -> float:
    """Altitude de l'œil ; `ground_z` lu sur le DEM s'il n'est pas renseigné."""
    if viewpoint.ground_z is not None:
        return viewpoint.eye_z
    s = dem if isinstance(dem, GridSampler) else GridSampler(dem)
    z = float(s.bilinear(np.array([viewpoint.x]), np.array([viewpoint.y]))[0])
    if math.isnan(z):
        raise ValueError(f"Point de vue {viewpoint.id} hors du DEM ou sur du nodata")
    return z + viewpoint.eye_height


class RayHorizonComputer:
    """Implémentation de `HorizonComputer` (protocole du domaine).

    Paramètres :
    * `refraction_k`, `earth_radius_m` : correction de courbure apparente.
    * `min_step_frac`, `max_step_frac` : pas d'échantillonnage en fraction de la résolution.
    * `chunk_elems` : nombre max d'échantillons traités à la fois (mémoire).
    """

    def __init__(
        self,
        refraction_k: float = REFRACTION_K,
        earth_radius_m: float = EARTH_RADIUS_M,
        min_step_frac: float = 0.5,
        max_step_frac: float = 1.0,
        chunk_elems: int = 4_000_000,
    ) -> None:
        """Crée le calculateur ; paramètres détaillés dans la docstring de la classe."""
        self.refraction_k = refraction_k
        self.earth_radius_m = earth_radius_m
        self.min_step_frac = min_step_frac
        self.max_step_frac = max_step_frac
        self.chunk_elems = chunk_elems

    def compute(
        self,
        dem: Raster,
        viewpoint: Viewpoint,
        az_step_deg: float = 0.1,
        max_distance_m: float = 50_000.0,
        min_distance_m: ArrayLike = 0.0,
    ) -> HorizonProfile:
        """Profil d'horizon. `min_distance_m` (scalaire ou par azimut) ignore le relief proche
        (ex. la zone déjà rendue finement par le moteur de panorama)."""
        sampler = GridSampler(dem)
        eye = eye_altitude(sampler, viewpoint)
        n_az = int(round(360.0 / az_step_deg))
        az = np.arange(n_az, dtype=np.float64) * az_step_deg
        dmin = np.broadcast_to(np.asarray(min_distance_m, dtype=np.float64), (n_az,))
        d0 = float(np.min(dmin))
        dist = ray_distances(
            dem.res,
            max_distance_m,
            az_step_deg,
            self.min_step_frac,
            self.max_step_frac,
            start_m=d0 if d0 > 0 else None,
        )
        drop = np.asarray(curvature_drop(dist, self.refraction_k, self.earth_radius_m))
        el_out = np.full(n_az, NO_DATA_ELEVATION_DEG)
        d_out = np.zeros(n_az)
        chunk = max(1, self.chunk_elems // dist.size)
        a_rad = np.radians(az)
        sin_a, cos_a = np.sin(a_rad), np.cos(a_rad)
        for i0 in range(0, n_az, chunk):
            sl = slice(i0, min(i0 + chunk, n_az))
            xs = viewpoint.x + sin_a[sl, None] * dist[None, :]
            ys = viewpoint.y + cos_a[sl, None] * dist[None, :]
            h = sampler.bilinear(xs, ys)
            tan_el = (h - drop[None, :] - eye) / dist[None, :]
            invalid = np.isnan(tan_el) | (dist[None, :] < dmin[sl, None])
            tan_el = np.where(invalid, -np.inf, tan_el)
            k = np.argmax(tan_el, axis=1)
            best = tan_el[np.arange(k.size), k]
            ok = np.isfinite(best)
            el_out[sl] = np.where(ok, np.degrees(np.arctan(best)), NO_DATA_ELEVATION_DEG)
            d_out[sl] = np.where(ok, dist[k], 0.0)
        return HorizonProfile(
            viewpoint_id=viewpoint.id,
            azimuths_deg=az,
            elevations_deg=el_out,
            distances_m=d_out,
            max_distance_m=max_distance_m,
            refraction_k=self.refraction_k,
        )


def horizon_elevation_angle(
    h: NDArray[np.float64],
    d: NDArray[np.float64],
    eye_z: float,
    k: float = REFRACTION_K,
) -> NDArray[np.float64]:
    """Élévation apparente (°) d'un point d'altitude h à la distance horizontale d."""
    return np.asarray(np.degrees(np.arctan2(h - np.asarray(curvature_drop(d, k)) - eye_z, d)))


def exit_distance(
    bbox: Bbox, x: float, y: float, az_deg: NDArray[np.float64]
) -> NDArray[np.float64]:
    """Distance horizontale du point (x, y) au bord de `bbox` le long de chaque azimut.

    0 si le point est hors de `bbox` et que le rayon n'y entre pas (ou en sort aussitôt).
    """
    a = np.radians(np.asarray(az_deg, dtype=np.float64))
    sx, sy = np.sin(a), np.cos(a)
    with np.errstate(divide="ignore", invalid="ignore"):
        tx = np.where(sx > 0, (bbox.xmax - x) / sx, np.where(sx < 0, (bbox.xmin - x) / sx, np.inf))
        ty = np.where(sy > 0, (bbox.ymax - y) / sy, np.where(sy < 0, (bbox.ymin - y) / sy, np.inf))
    return np.asarray(np.maximum(np.minimum(tx, ty), 0.0))


def reach_distance(bbox: Bbox, x: float, y: float) -> float:
    """Plus grande distance utile d'un rayon horizontal issu de (x, y) dans `bbox`.

    Distance au bord le plus éloigné selon les axes (rayon du cercle couvert « au mieux »).
    """
    return float(max(x - bbox.xmin, bbox.xmax - x, y - bbox.ymin, bbox.ymax - y, 0.0))


def layer_min_distances(
    dems: Sequence[Raster],
    x: float,
    y: float,
    az_deg: NDArray[np.float64],
    start: NDArray[np.float64] | float = 0.0,
) -> list[NDArray[np.float64]]:
    """Distances de début de chaque DEM d'une cascade (du plus fin au plus grossier).

    Le DEM k n'est utilisé qu'au-delà de la zone couverte par les DEM plus fins
    (`exit_distance` de leur emprise) et au-delà de `start` (ex. le bord de la scène proche).
    """
    cur = np.broadcast_to(np.asarray(start, dtype=np.float64), az_deg.shape).copy()
    out: list[NDArray[np.float64]] = []
    for dem in dems:
        out.append(cur.copy())
        bb = dem.bbox
        if bb.contains(x, y):
            cur = np.maximum(cur, exit_distance(bb, x, y, az_deg))
    return out


def combined_horizon(
    dems: Sequence[Raster],
    viewpoint: Viewpoint,
    az_step_deg: float = 0.1,
    max_distance_m: float | None = None,
    min_distance_m: ArrayLike = 0.0,
    computer: RayHorizonComputer | None = None,
) -> HorizonProfile:
    """Horizon sur une cascade de DEM triés du plus fin au plus grossier.

    Chaque DEM couvre l'anneau qui commence où s'arrête le précédent ; l'horizon retenu est
    le maximum des élévations (et la distance de crête correspondante). `max_distance_m`
    None = portée de chaque DEM (`reach_distance`). `viewpoint.ground_z` doit être renseigné
    ou lisible sur le premier DEM.
    """
    if not dems:
        raise ValueError("Aucun DEM pour l'horizon")
    comp = computer or RayHorizonComputer()
    if viewpoint.ground_z is None:
        for dem in dems:
            try:
                z = eye_altitude(dem, viewpoint) - viewpoint.eye_height
            except ValueError:
                continue
            viewpoint = viewpoint.with_ground(z)
            break
        else:
            raise ValueError(f"Point de vue {viewpoint.id} hors de tous les DEM")
    n = int(round(360.0 / az_step_deg))
    az = np.arange(n, dtype=np.float64) * az_step_deg
    starts = layer_min_distances(dems, viewpoint.x, viewpoint.y, az, np.asarray(min_distance_m))
    best: HorizonProfile | None = None
    reach = 0.0
    for dem, dmin in zip(dems, starts, strict=True):
        r = reach_distance(dem.bbox, viewpoint.x, viewpoint.y)
        md = r if max_distance_m is None else min(max_distance_m, r)
        if md <= 0:
            continue
        reach = max(reach, md)
        p = comp.compute(dem, viewpoint, az_step_deg, md, min_distance_m=dmin)
        if best is None:
            best = p
            continue
        take = p.elevations_deg > best.elevations_deg
        best = HorizonProfile(
            viewpoint.id,
            az,
            np.where(take, p.elevations_deg, best.elevations_deg),
            np.where(take, p.distances_m, best.distances_m),
            max_distance_m=reach,
            refraction_k=comp.refraction_k,
        )
    if best is None:
        raise ValueError(f"Point de vue {viewpoint.id} hors de tous les DEM")
    return HorizonProfile(
        best.viewpoint_id,
        best.azimuths_deg,
        best.elevations_deg,
        best.distances_m,
        max_distance_m=reach,
        refraction_k=best.refraction_k,
    )
