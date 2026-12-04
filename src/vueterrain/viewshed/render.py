"""Rendu panoramique par lancer de rayons sur la grille MNS (numpy pur).

Principe (ADR 0003) :

1. Terrain : pour chaque colonne d'azimut, on échantillonne le MNS le long du rayon
   horizontal (distances `ray_distances`, partagées par toutes les colonnes) et on calcule
   la tangente de l'élévation apparente (courbure + réfraction incluses). Le maximum courant
   (« horizon progressif ») est croissant le long du rayon : le premier échantillon où il
   dépasse l'élévation d'un pixel est la première surface touchée par ce pixel. Une seule
   recherche dichotomique vectorisée (`searchsorted` sur toutes les colonnes décalées)
   remplit ainsi tout le panorama avec une occlusion exacte (équivalent d'un z-buffer en
   angle). La distance est raffinée par interpolation linéaire entre deux échantillons.
2. Fond : au-delà de la scène, horizon lointain (`HorizonProfile` fourni ou calculé sur
   `scene.far_dem`) -> FAR_HORIZON ; sinon ciel.
3. Objets : intersection analytique rayon/boîte orientée ou rayon/cylindre pour chaque pixel
   de la fenêtre angulaire de l'objet, comparée à la profondeur courante (composition
   exacte, sans re-rendu du terrain : `composite_objects`).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace

import numpy as np
from numpy.typing import NDArray

from vueterrain.domain import (
    ABOVE_GROUND_THRESHOLD_M,
    EARTH_RADIUS_M,
    REFRACTION_K,
    Bbox,
    HorizonProfile,
    PanoramaBuffers,
    PanoramaSpec,
    Raster,
    SceneObject,
    SurfaceClass,
    TerrainScene,
    Viewpoint,
)
from vueterrain.horizon import (
    NO_DATA_ELEVATION_DEG,
    GridSampler,
    RayHorizonComputer,
    curvature_drop,
    ray_distances,
)
from vueterrain.viewshed.raycast import intersect_object, object_window

F64 = NDArray[np.float64]

SKY_ZENITH = np.array([95.0, 150.0, 215.0])
SKY_HORIZON = np.array([205.0, 225.0, 245.0])
CLASS_COLORS = {
    SurfaceClass.NEAR_GROUND: np.array([168.0, 156.0, 112.0]),
    SurfaceClass.ABOVE_GROUND: np.array([70.0, 115.0, 55.0]),
    SurfaceClass.FAR_HORIZON: np.array([115.0, 125.0, 120.0]),
}
HAZE_DISTANCE_M = 15_000.0


def place_viewpoint(scene: TerrainScene, viewpoint: Viewpoint) -> Viewpoint:
    """Renseigne `ground_z` depuis le MNT si besoin."""
    if viewpoint.ground_z is not None:
        return viewpoint
    return viewpoint.with_ground(scene.ground_z(viewpoint.x, viewpoint.y))


def place_object(scene: TerrainScene, obj: SceneObject) -> SceneObject:
    """Renseigne `base_z` depuis le MNT si besoin."""
    if obj.base_z is not None:
        return obj
    return replace(obj, base_z=scene.ground_z(obj.x, obj.y))


def exit_distance(bbox: Bbox, x: float, y: float, az_deg: F64) -> F64:
    """Distance horizontale du point (x, y) au bord de `bbox` le long de chaque azimut."""
    a = np.radians(az_deg)
    sx, sy = np.sin(a), np.cos(a)
    with np.errstate(divide="ignore", invalid="ignore"):
        tx = np.where(sx > 0, (bbox.xmax - x) / sx, np.where(sx < 0, (bbox.xmin - x) / sx, np.inf))
        ty = np.where(sy > 0, (bbox.ymax - y) / sy, np.where(sy < 0, (bbox.ymin - y) / sy, np.inf))
    return np.asarray(np.maximum(np.minimum(tx, ty), 0.0))


def hex_to_rgb(color: str) -> F64:
    h = color.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    try:
        return np.array([int(h[i : i + 2], 16) for i in (0, 2, 4)], dtype=np.float64)
    except ValueError:
        return np.array([139.0, 90.0, 43.0])


def light_vector(az_deg: float = 315.0, alt_deg: float = 45.0) -> F64:
    a, e = math.radians(az_deg), math.radians(alt_deg)
    return np.array([math.sin(a) * math.cos(e), math.cos(a) * math.cos(e), math.sin(e)])


def hillshade(dsm: Raster, light: F64) -> Raster:
    """Ombrage lambertien [0, 1] du MNS (lumière `light`, vecteur unitaire vers la source)."""
    z = np.asarray(dsm.data, dtype=np.float64)
    gy, gx = np.gradient(np.nan_to_num(z, nan=float(np.nanmean(z)) if z.size else 0.0), dsm.res)
    # ligne croissante = sud : dz/dy(nord) = -gy
    nx, ny, nz = -gx, gy, np.ones_like(z)
    norm = np.sqrt(nx * nx + ny * ny + 1.0)
    shade = np.clip((nx * light[0] + ny * light[1] + nz * light[2]) / norm, 0.0, 1.0)
    return Raster(shade.astype(np.float32), dsm.transform, dsm.crs)


class RayMarchRenderer:
    """Implémentation de `PanoramaRenderer` (lancer de rayons numpy sur le MNS)."""

    def __init__(
        self,
        min_step_frac: float = 0.5,
        max_step_frac: float = 1.0,
        chunk_elems: int = 6_000_000,
        horizon_computer: RayHorizonComputer | None = None,
        far_max_distance_m: float = 50_000.0,
        refraction_k: float = REFRACTION_K,
        earth_radius_m: float = EARTH_RADIUS_M,
        above_ground_threshold_m: float = ABOVE_GROUND_THRESHOLD_M,
        light_az_deg: float = 315.0,
        light_alt_deg: float = 45.0,
    ) -> None:
        self.min_step_frac = min_step_frac
        self.max_step_frac = max_step_frac
        self.chunk_elems = chunk_elems
        self.horizon_computer = horizon_computer or RayHorizonComputer(refraction_k=refraction_k)
        self.far_max_distance_m = far_max_distance_m
        self.refraction_k = refraction_k
        self.earth_radius_m = earth_radius_m
        self.above_ground_threshold_m = above_ground_threshold_m
        self.light = light_vector(light_az_deg, light_alt_deg)

    # ------------------------------------------------------------------ API publique
    def render(
        self,
        scene: TerrainScene,
        viewpoint: Viewpoint,
        spec: PanoramaSpec,
        objects: Sequence[SceneObject] = (),
        horizon: HorizonProfile | None = None,
        with_color: bool = True,
    ) -> PanoramaBuffers:
        vp = place_viewpoint(scene, viewpoint)
        buf = self.render_terrain(scene, vp, spec, horizon, with_color)
        if objects:
            buf = self.composite_objects(buf, scene, vp, objects, with_color, copy=False)
        return buf

    def far_horizon(
        self, scene: TerrainScene, viewpoint: Viewpoint, az_step_deg: float
    ) -> HorizonProfile | None:
        """Horizon lointain calculé sur `scene.far_dem`, en ignorant la zone proche."""
        if scene.far_dem is None:
            return None
        vp = place_viewpoint(scene, viewpoint)
        n = int(round(360.0 / az_step_deg))
        az = np.arange(n, dtype=np.float64) * az_step_deg
        dmin = exit_distance(scene.bbox, vp.x, vp.y, az)
        return self.horizon_computer.compute(
            scene.far_dem, vp, az_step_deg, self.far_max_distance_m, min_distance_m=dmin
        )

    def render_terrain(
        self,
        scene: TerrainScene,
        viewpoint: Viewpoint,
        spec: PanoramaSpec,
        horizon: HorizonProfile | None = None,
        with_color: bool = True,
    ) -> PanoramaBuffers:
        vp = place_viewpoint(scene, viewpoint)
        eye = vp.eye_z
        H, W = spec.height, spec.width
        az = spec.azimuths()
        el = spec.elevations()
        el_rad = np.radians(el)
        tan_e = np.tan(el_rad)
        bb = scene.dsm.bbox
        corners = np.array([[bb.xmin, bb.ymin], [bb.xmin, bb.ymax], [bb.xmax, bb.ymin]])
        corners = np.vstack([corners, [[bb.xmax, bb.ymax]]])
        max_d = float(np.hypot(corners[:, 0] - vp.x, corners[:, 1] - vp.y).max())
        dist = ray_distances(
            scene.dsm.res, max_d, spec.az_res_deg, self.min_step_frac, self.max_step_frac
        )
        d_full = np.concatenate([[0.0], dist])
        n_s = d_full.size
        drop = np.asarray(curvature_drop(d_full, self.refraction_k, self.earth_radius_m))
        dsm_s = GridSampler(scene.dsm)
        chm_s = GridSampler(scene.canopy_height())
        z_here = float(dsm_s.bilinear(np.array([vp.x]), np.array([vp.y]))[0])
        if math.isnan(z_here) or z_here >= eye:
            z_here = eye - vp.eye_height
        z_here = min(z_here, eye - 1e-3)

        depth = np.full((W, H), np.inf)
        ids = np.zeros((W, H), np.int32)
        hdist = np.full((W, H), np.nan)  # distance horizontale du point touché
        a_rad = np.radians(az)
        sin_a, cos_a = np.sin(a_rad), np.cos(a_rad)
        chunk = max(1, self.chunk_elems // n_s)
        for c0 in range(0, W, chunk):
            sl = slice(c0, min(c0 + chunk, W))
            C = sl.stop - sl.start
            xs = vp.x + sin_a[sl, None] * dist[None, :]
            ys = vp.y + cos_a[sl, None] * dist[None, :]
            z = dsm_s.bilinear(xs, ys)
            chm = chm_s.bilinear(xs, ys)
            h = np.empty((C, n_s))
            h[:, 0] = z_here - eye
            h[:, 1:] = z - drop[None, 1:] - eye
            with np.errstate(divide="ignore", invalid="ignore"):
                tan_t = h / d_full[None, :]
            tan_t[:, 0] = -np.inf
            tan_t[np.isnan(tan_t)] = -np.inf
            run = np.maximum.accumulate(tan_t, axis=1)
            ang = np.arctan(run)  # -inf -> -pi/2
            ang[:, 0] = -3.0  # sentinelle strictement sous toute élévation
            offs = np.arange(C, dtype=np.float64)[:, None] * 10.0
            keys = (ang + offs).ravel()
            q = (el_rad[None, :] + offs).ravel()
            j = np.searchsorted(keys, q, side="left").reshape(C, H)
            j -= np.arange(C)[:, None] * n_s
            hit = j < n_s
            jj = np.clip(j, 1, n_s - 1)
            h_prev = np.take_along_axis(h, jj - 1, axis=1)
            h_cur = np.take_along_axis(h, jj, axis=1)
            d_prev, d_cur = d_full[jj - 1], d_full[jj]
            f_prev = h_prev - d_prev * tan_e[None, :]
            f_cur = h_cur - d_cur * tan_e[None, :]
            with np.errstate(divide="ignore", invalid="ignore"):
                t = np.clip(f_prev / (f_prev - f_cur), 0.0, 1.0)
            t = np.where(np.isfinite(t), t, 1.0)
            dh = d_prev + t * (d_cur - d_prev)
            chm_hit = np.take_along_axis(
                np.concatenate([np.zeros((C, 1)), chm], axis=1), jj, axis=1
            )
            above = np.nan_to_num(chm_hit) > self.above_ground_threshold_m
            depth[sl] = np.where(hit, dh / np.cos(el_rad)[None, :], np.inf)
            hdist[sl] = np.where(hit, dh, np.nan)
            ids[sl] = np.where(
                hit,
                np.where(above, SurfaceClass.ABOVE_GROUND, SurfaceClass.NEAR_GROUND),
                SurfaceClass.SKY,
            )

        # Fond : horizon lointain au-delà de la scène proche
        if horizon is None and scene.far_dem is not None:
            horizon = self.far_horizon(scene, vp, spec.az_res_deg)
        if horizon is not None:
            hz_el = horizon.elevation_at(az)
            idx = np.searchsorted(horizon.azimuths_deg, np.mod(az, 360.0))
            idx = np.mod(idx, horizon.azimuths_deg.size)
            prev = np.mod(idx - 1, horizon.azimuths_deg.size)
            pick_prev = np.abs(
                (np.mod(az - horizon.azimuths_deg[prev] + 180.0, 360.0)) - 180.0
            ) < np.abs((np.mod(az - horizon.azimuths_deg[idx] + 180.0, 360.0)) - 180.0)
            hz_d = horizon.distances_m[np.where(pick_prev, prev, idx)]
            exit_d = exit_distance(bb, vp.x, vp.y, az)
            col_ok = (hz_el > NO_DATA_ELEVATION_DEG) & (hz_d > exit_d)
            far = (ids == SurfaceClass.SKY) & col_ok[:, None] & (el[None, :] <= hz_el[:, None])
            ids[far] = SurfaceClass.FAR_HORIZON
            far_depth = hz_d[:, None] / np.cos(el_rad)[None, :]
            depth = np.where(far, far_depth, depth)
            hdist = np.where(far, hz_d[:, None], hdist)

        depth_hw = np.ascontiguousarray(depth.T).astype(np.float32)
        ids_hw = np.ascontiguousarray(ids.T)
        color = None
        if with_color:
            color = self._terrain_color(scene, vp, spec, ids_hw, depth_hw, hdist.T)
        return PanoramaBuffers(spec, depth_hw, ids_hw, color, viewpoint_id=vp.id)

    def composite_objects(
        self,
        reference: PanoramaBuffers,
        scene: TerrainScene,
        viewpoint: Viewpoint,
        objects: Sequence[SceneObject],
        with_color: bool = True,
        copy: bool = True,
    ) -> PanoramaBuffers:
        """Ajoute les objets (ID OBJECT_BASE + i) à des buffers de terrain déjà rendus.

        Résultat identique à `render(..., objects)` ; la référence n'est pas modifiée si
        `copy` est vrai.
        """
        vp = place_viewpoint(scene, viewpoint)
        spec = reference.spec
        eye = (vp.x, vp.y, vp.eye_z)
        depth = reference.depth.copy() if copy else reference.depth
        ids = reference.ids.copy() if copy else reference.ids
        color = reference.color
        if color is not None and copy:
            color = color.copy()
        if not with_color:
            color = None
        for i, obj0 in enumerate(objects):
            obj = place_object(scene, obj0)
            win = object_window(obj, eye, spec)
            if win.empty:
                continue
            t, nx, ny, nz = intersect_object(obj, eye, spec, win)
            sub = np.ix_(win.rows, win.cols)
            vis = t < depth[sub]
            if not vis.any():
                continue
            d_sub = depth[sub]
            d_sub[vis] = t[vis]
            depth[sub] = d_sub
            i_sub = ids[sub]
            i_sub[vis] = SurfaceClass.OBJECT_BASE + i
            ids[sub] = i_sub
            if color is not None:
                lam = np.clip(nx * self.light[0] + ny * self.light[1] + nz * self.light[2], 0, 1)
                rgb = hex_to_rgb(obj.color)[None, None, :] * (0.55 + 0.45 * lam)[..., None]
                c_sub = color[sub]
                c_sub[vis] = np.clip(rgb[vis], 0, 255).astype(np.uint8)
                color[sub] = c_sub
        return PanoramaBuffers(spec, depth, ids, color, viewpoint_id=reference.viewpoint_id)

    # ------------------------------------------------------------------ couleur
    def _terrain_color(
        self,
        scene: TerrainScene,
        vp: Viewpoint,
        spec: PanoramaSpec,
        ids: NDArray[np.int32],
        depth: NDArray[np.float32],
        hdist: F64,
    ) -> NDArray[np.uint8]:
        H, W = ids.shape
        el = spec.elevations()
        t = np.clip(el / 30.0, 0.0, 1.0)[:, None, None]
        sky = SKY_HORIZON * (1 - t) + SKY_ZENITH * t
        out = np.broadcast_to(sky, (H, W, 3)).copy()
        terrain = (ids == SurfaceClass.NEAR_GROUND) | (ids == SurfaceClass.ABOVE_GROUND)
        if terrain.any():
            rr, cc = np.nonzero(terrain)
            a = np.radians(spec.azimuths()[cc])
            dh = hdist[rr, cc]
            x = vp.x + dh * np.sin(a)
            y = vp.y + dh * np.cos(a)
            rgb = None
            if scene.ortho is not None and scene.ortho.data.ndim == 3:
                rgb = _sample_rgb(scene.ortho, x, y)
            shade = GridSampler(hillshade(scene.dsm, self.light)).nearest(x, y)
            shade = np.nan_to_num(shade, nan=0.7)
            if rgb is None:
                base = np.where(
                    (ids[rr, cc] == SurfaceClass.ABOVE_GROUND)[:, None],
                    CLASS_COLORS[SurfaceClass.ABOVE_GROUND][None, :],
                    CLASS_COLORS[SurfaceClass.NEAR_GROUND][None, :],
                )
                rgb = base * (0.45 + 0.55 * shade)[:, None]
            out[rr, cc] = rgb
        far = ids == SurfaceClass.FAR_HORIZON
        out[far] = CLASS_COLORS[SurfaceClass.FAR_HORIZON]
        # Brume atmosphérique
        d = np.where(np.isfinite(depth), depth, 0.0).astype(np.float64)
        haze = (1.0 - np.exp(-d / HAZE_DISTANCE_M))[..., None]
        out = out * (1 - haze) + SKY_HORIZON[None, None, :] * haze
        return np.clip(out, 0, 255).astype(np.uint8)


def _sample_rgb(ortho: Raster, x: F64, y: F64) -> F64 | None:
    r, c = ortho.transform.xy_to_rc(x, y)
    rows, cols = ortho.shape
    ri = np.clip(np.rint(r), 0, rows - 1).astype(np.int64)
    ci = np.clip(np.rint(c), 0, cols - 1).astype(np.int64)
    return np.asarray(ortho.data[ri, ci, :3], dtype=np.float64)
