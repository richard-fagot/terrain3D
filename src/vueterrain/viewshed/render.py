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
import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

import numpy as np
from numpy.typing import NDArray

from vueterrain.domain import (
    ABOVE_GROUND_THRESHOLD_M,
    EARTH_RADIUS_M,
    REFRACTION_K,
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
    combined_horizon,
    curvature_drop,
    exit_distance,
    layer_min_distances,
    ray_distances,
    reach_distance,
)
from vueterrain.viewshed.raycast import PixelWindow, intersect_object, object_window

F64 = NDArray[np.float64]

SKY_ZENITH = np.array([95.0, 150.0, 215.0])
SKY_HORIZON = np.array([205.0, 225.0, 245.0])
CLASS_COLORS = {
    SurfaceClass.NEAR_GROUND: np.array([168.0, 156.0, 112.0]),
    SurfaceClass.ABOVE_GROUND: np.array([70.0, 115.0, 55.0]),
    SurfaceClass.FAR_HORIZON: np.array([115.0, 125.0, 120.0]),
}
HAZE_DISTANCE_M = 30_000.0
HAZE_MAX = 0.7  # brume maximale (le relief à 100 km reste lisible)
RIDGE_DEPTH_RATIO = 1.25


@dataclass(frozen=True, slots=True)
class RenderStyle:
    """Paramètres de colorisation (n'affectent ni la profondeur ni les ID).

    `PANORAMA_STYLE` (défaut) : panorama d'analyse lisible (liserés de crête marqués).
    `NATURAL_STYLE` : vue humaine (ADR 0011) : ciel en dégradé exponentiel, perspective
    atmosphérique bleutée, ombrage doux, ortho interpolée, liserés discrets, ortho de l'anneau
    intermédiaire (ADR 0012), soleil 200°/45° et objets ombrés par face avec contour fin.
    """

    sky_horizon: tuple[float, float, float] = (205.0, 225.0, 245.0)
    sky_zenith: tuple[float, float, float] = (95.0, 150.0, 215.0)
    sky_scale_deg: float = 30.0  # linéaire jusqu'à cette élévation (ou e-folding si exp)
    sky_exponential: bool = False
    haze_color: tuple[float, float, float] = (205.0, 225.0, 245.0)
    haze_distance_m: float = HAZE_DISTANCE_M
    haze_max: float = HAZE_MAX
    crest_factor: float = 0.55  # assombrissement du liseré de crête (1 = aucun)
    crest_ratio: float = RIDGE_DEPTH_RATIO
    ortho_bilinear: bool = False
    ortho_light: tuple[float, float] = (0.75, 0.25)  # couleur × (a + b·ombrage)
    far_light: tuple[float, float] = (0.35, 0.65)
    natural_tint: bool = False  # hors ortho : teinte paysagère plutôt que la moyenne de l'ortho
    near_blend_m: tuple[float, float] = (1000.0, 4000.0)  # raccord ortho -> hypsométrie
    far_saturation: float = 1.0  # saturation de la teinte hypsométrique (1 = inchangée)
    # Soleil (None : lumière du constructeur, défaut 315°/45° cartographique)
    sun_az_deg: float | None = None
    sun_alt_deg: float = 45.0
    # Ortho de l'anneau intermédiaire (ADR 0012) : fondu sur `mid_ortho_fade_m` au bord de son
    # emprise, et raccord progressif depuis l'ortho de la zone sur `mid_ortho_blend_m`
    # (au plus 1/4 du petit côté de la zone) à l'intérieur de la zone
    mid_ortho_fade_m: float = 300.0
    mid_ortho_blend_m: float = 15.0
    # Objets : couleur × (ambiante + ciel·(½ + ½ n·soleil_h) + zénith·nz⁺ + diffus·(n·soleil)⁺),
    # × (1 − ao·(1 − hauteur relative)) ; contour (silhouette, arêtes) × `object_outline`
    object_light: tuple[float, float, float, float] = (0.55, 0.0, 0.0, 0.45)
    object_ao: float = 0.0
    object_outline: float = 1.0  # 1 = pas de contour
    # Grain de sol au premier plan (vue humaine) : luminance × (1 + a·bruit(x, y)), bruit de
    # valeur ancré au monde (5 cm à 1 m), fondu linéaire entre les deux distances (m). Une
    # ortho à 20 cm vue à 2 m n'est sinon qu'un aplat flou.
    ground_detail: float = 0.0
    ground_detail_range_m: tuple[float, float] = (6.0, 40.0)


PANORAMA_STYLE = RenderStyle()
NATURAL_STYLE = RenderStyle(
    sky_horizon=(214.0, 228.0, 240.0),
    sky_zenith=(78.0, 128.0, 196.0),
    sky_scale_deg=14.0,
    sky_exponential=True,
    haze_color=(178.0, 196.0, 218.0),
    haze_distance_m=22_000.0,
    haze_max=0.78,
    crest_factor=1.0,  # pas de liseré : la brume sépare les plans successifs
    ortho_bilinear=True,
    ortho_light=(0.8, 0.35),
    far_light=(0.4, 0.7),
    natural_tint=True,
    near_blend_m=(300.0, 3000.0),
    far_saturation=0.75,
    sun_az_deg=200.0,  # comme import_blender.py (SUN_AZ, SUN_ELEV)
    sun_alt_deg=45.0,
    object_light=(0.62, 0.2, 0.1, 0.5),
    object_ao=0.12,
    object_outline=0.72,
    ground_detail=0.14,
)


def place_viewpoint(scene: TerrainScene, viewpoint: Viewpoint) -> Viewpoint:
    """Renseigne `ground_z` depuis le MNT si besoin."""
    if viewpoint.ground_z is not None:
        return viewpoint
    return viewpoint.with_ground(scene.ground_z(viewpoint.x, viewpoint.y))


def place_object(scene: TerrainScene, obj: SceneObject) -> SceneObject:
    """Renseigne `base_z` depuis le MNT si besoin : minimum du MNT sur l'emprise (ADR 0008).

    Même règle que les exports (`objects.place_on_terrain`) : l'objet ne flotte jamais.
    """
    if obj.base_z is not None:
        return obj
    from vueterrain.objects.mesh import ground_base_z  # import local : trimesh non requis ici

    return replace(obj, base_z=ground_base_z(obj, scene.dtm, "min"))


def hex_to_rgb(color: str) -> F64:
    """Couleur « #RRGGBB » ou « #RGB » en triplet 0–255 ; bois par défaut si invalide."""
    h = color.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    try:
        return np.array([int(h[i : i + 2], 16) for i in (0, 2, 4)], dtype=np.float64)
    except ValueError:
        return np.array([139.0, 90.0, 43.0])


def light_vector(az_deg: float = 315.0, alt_deg: float = 45.0) -> F64:
    """Vecteur unitaire vers la source lumineuse (azimut et hauteur en degrés)."""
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
        far_max_distance_m: float | None = None,
        refraction_k: float = REFRACTION_K,
        earth_radius_m: float = EARTH_RADIUS_M,
        above_ground_threshold_m: float = ABOVE_GROUND_THRESHOLD_M,
        light_az_deg: float | None = None,
        light_alt_deg: float | None = None,
        style: RenderStyle = PANORAMA_STYLE,
    ) -> None:
        """Paramètres du lancer de rayons (pas, lot mémoire, horizon, courbure, lumière) ;
        `style` : colorisation (`PANORAMA_STYLE` par défaut, `NATURAL_STYLE` pour la vue).

        Lumière : `light_az_deg`/`light_alt_deg` si donnés, sinon le soleil du style
        (`sun_az_deg`, `sun_alt_deg`), sinon 315°/45°."""
        self.min_step_frac = min_step_frac
        self.max_step_frac = max_step_frac
        self.chunk_elems = chunk_elems
        self.horizon_computer = horizon_computer or RayHorizonComputer(refraction_k=refraction_k)
        self.far_max_distance_m = far_max_distance_m
        self.refraction_k = refraction_k
        self.earth_radius_m = earth_radius_m
        self.above_ground_threshold_m = above_ground_threshold_m
        if light_az_deg is None:
            light_az_deg = 315.0 if style.sun_az_deg is None else style.sun_az_deg
        if light_alt_deg is None:
            light_alt_deg = 45.0 if style.sun_az_deg is None else style.sun_alt_deg
        self.light = light_vector(light_az_deg, light_alt_deg)
        self.style = style

    # ------------------------------------------------------------------ API publique
    def render(
        self,
        scene: TerrainScene,
        viewpoint: Viewpoint,
        spec: PanoramaSpec,
        objects: Sequence[SceneObject] = (),
        horizon: HorizonProfile | None = None,
        with_color: bool = True,
        far_dems: Sequence[Raster] | None = None,
    ) -> PanoramaBuffers:
        """`far_dems` (extension) : cascade de DEM lointains, défaut `[scene.far_dem]`."""
        vp = place_viewpoint(scene, viewpoint)
        buf = self.render_terrain(scene, vp, spec, horizon, with_color, far_dems)
        if objects:
            buf = self.composite_objects(buf, scene, vp, objects, with_color, copy=False)
        return buf

    def far_horizon(
        self,
        scene: TerrainScene,
        viewpoint: Viewpoint,
        az_step_deg: float,
        far_dems: Sequence[Raster] | None = None,
    ) -> HorizonProfile | None:
        """Horizon lointain sur la cascade de DEM, en ignorant la zone proche (scène)."""
        dems = self.far_dems(scene, far_dems)
        if not dems:
            return None
        vp = place_viewpoint(scene, viewpoint)
        n = int(round(360.0 / az_step_deg))
        az = np.arange(n, dtype=np.float64) * az_step_deg
        dmin = exit_distance(scene.bbox, vp.x, vp.y, az)
        return combined_horizon(
            dems, vp, az_step_deg, self.far_max_distance_m, dmin, self.horizon_computer
        )

    def far_dems(
        self, scene: TerrainScene, far_dems: Sequence[Raster] | None = None
    ) -> list[Raster]:
        """Cascade lointaine (du plus fin au plus grossier).

        Défaut : `(*scene.mid_dems, scene.far_dem)` (ADR 0006) ; `far_dems` explicite sinon.
        """
        if far_dems is not None:
            return list(far_dems)
        dems = list(scene.mid_dems)
        if scene.far_dem is not None:
            dems.append(scene.far_dem)
        return dems

    def render_terrain(
        self,
        scene: TerrainScene,
        viewpoint: Viewpoint,
        spec: PanoramaSpec,
        horizon: HorizonProfile | None = None,
        with_color: bool = True,
        far_dems: Sequence[Raster] | None = None,
    ) -> PanoramaBuffers:
        """Rendu du terrain seul.

        Fond : si `horizon` est fourni, silhouette FAR_HORIZON (profondeur = distance de
        crête) ; sinon, lancer de rayons sur la cascade `far_dems` (défaut : `scene.far_dem`)
        au-delà de la scène, avec profondeur par pixel et ombrage (relief lointain étagé).
        """
        vp = place_viewpoint(scene, viewpoint)
        bb = scene.dsm.bbox
        if not bb.contains(vp.x, vp.y):
            warnings.warn(
                f"Point de vue {vp.id} ({vp.x:.1f}, {vp.y:.1f}) hors de la grille de la scène : "
                "le premier plan est incomplet",
                stacklevel=2,
            )
        eye = vp.eye_z
        az = spec.azimuths()
        el_rad = np.radians(spec.elevations())
        a_rad = np.radians(az)
        corners = np.array(
            [[bb.xmin, bb.ymin], [bb.xmin, bb.ymax], [bb.xmax, bb.ymin], [bb.xmax, bb.ymax]]
        )
        max_d = float(np.hypot(corners[:, 0] - vp.x, corners[:, 1] - vp.y).max())
        dsm_s = GridSampler(scene.dsm)
        z_here = float(dsm_s.bilinear(np.array([vp.x]), np.array([vp.y]))[0])
        if math.isnan(z_here) or z_here >= eye:
            z_here = eye - vp.eye_height
        z_here = min(z_here, eye - 1e-3)

        # 1. Zone proche (MNS)
        dist = ray_distances(
            scene.dsm.res, max_d, spec.az_res_deg, self.min_step_frac, self.max_step_frac
        )
        hit, hdist, above = self._march(
            dsm_s,
            GridSampler(scene.canopy_height()),
            dist,
            eye,
            (vp.x, vp.y),
            a_rad,
            el_rad,
            first=(0.0, z_here - eye),
        )
        ids = np.where(
            hit,
            np.where(above, SurfaceClass.ABOVE_GROUND, SurfaceClass.NEAR_GROUND),
            SurfaceClass.SKY,
        ).astype(np.int32)
        layer = np.where(hit, 0, -1).astype(np.int8)  # 0 = scène, k + 1 = DEM lointain k

        # 2. Fond
        dems = self.far_dems(scene, far_dems)
        exit_d = exit_distance(bb, vp.x, vp.y, az)
        if horizon is not None:
            self._fill_from_profile(horizon, az, exit_d, el_rad, ids, hdist)
            layer[(ids == SurfaceClass.FAR_HORIZON) & (layer < 0)] = 1
        elif dems:
            starts = layer_min_distances(dems, vp.x, vp.y, az, exit_d)
            for k, (dem, dmin) in enumerate(zip(dems, starts, strict=True)):
                reach = reach_distance(dem.bbox, vp.x, vp.y)
                if self.far_max_distance_m is not None:
                    reach = min(reach, self.far_max_distance_m)
                d0 = float(np.min(dmin))
                if reach <= d0:
                    continue
                fdist = ray_distances(
                    dem.res,
                    reach,
                    spec.az_res_deg,
                    self.min_step_frac,
                    self.max_step_frac,
                    start_m=max(d0, 1e-3),
                )
                fhit, fdh, _ = self._march(
                    GridSampler(dem), None, fdist, eye, (vp.x, vp.y), a_rad, el_rad, dmin=dmin
                )
                new = fhit & (ids == SurfaceClass.SKY)
                ids[new] = SurfaceClass.FAR_HORIZON
                hdist[new] = fdh[new]
                layer[new] = k + 1

        depth = np.where(np.isfinite(hdist), hdist / np.cos(el_rad)[None, :], np.inf)
        depth_hw = np.ascontiguousarray(depth.T).astype(np.float32)
        ids_hw = np.ascontiguousarray(ids.T)
        color = None
        if with_color:
            color = self._terrain_color(
                scene, vp, spec, ids_hw, depth_hw, np.ascontiguousarray(hdist.T), layer.T, dems
            )
        return PanoramaBuffers(spec, depth_hw, ids_hw, color, viewpoint_id=vp.id)

    def _march(
        self,
        sampler: GridSampler,
        chm_sampler: GridSampler | None,
        dist: F64,
        eye: float,
        xy: tuple[float, float],
        a_rad: F64,
        el_rad: F64,
        first: tuple[float, float] | None = None,
        dmin: F64 | None = None,
    ) -> tuple[NDArray[np.bool_], F64, NDArray[np.bool_]]:
        """Horizon progressif sur une grille ; retourne (touché, dist. horizontale, sursol),
        de forme (W, H).

        `first` = (distance, hauteur relative à l'œil) d'un échantillon initial (le sol sous
        l'œil pour la scène proche) ; `dmin` (W,) ignore, par colonne, les échantillons plus
        proches (zone déjà rendue par une couche plus fine).
        """
        W, H = a_rad.size, el_rad.size
        tan_e = np.tan(el_rad)
        if first is not None:
            d_full = np.concatenate([[first[0]], dist])
        else:
            d_full = np.concatenate([[dist[0]], dist])
        n_s = d_full.size
        drop = np.asarray(curvature_drop(d_full, self.refraction_k, self.earth_radius_m))
        hit_o = np.zeros((W, H), bool)
        dh_o = np.full((W, H), np.nan)
        above_o = np.zeros((W, H), bool)
        sin_a, cos_a = np.sin(a_rad), np.cos(a_rad)
        chunk = max(1, self.chunk_elems // n_s)
        for c0 in range(0, W, chunk):
            sl = slice(c0, min(c0 + chunk, W))
            C = sl.stop - sl.start
            xs = xy[0] + sin_a[sl, None] * dist[None, :]
            ys = xy[1] + cos_a[sl, None] * dist[None, :]
            z = sampler.bilinear(xs, ys)
            h = np.empty((C, n_s))
            h[:, 1:] = z - drop[None, 1:] - eye
            h[:, 0] = first[1] if first is not None else np.nan
            if dmin is not None:
                h[np.broadcast_to(d_full[None, :] < dmin[sl, None], h.shape)] = np.nan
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
            hit_o[sl] = hit
            dh_o[sl] = np.where(hit, d_prev + t * (d_cur - d_prev), np.nan)
            if chm_sampler is not None:
                chm = chm_sampler.bilinear(xs, ys)
                chm_hit = np.take_along_axis(
                    np.concatenate([np.zeros((C, 1)), chm], axis=1), jj, axis=1
                )
                above_o[sl] = hit & (np.nan_to_num(chm_hit) > self.above_ground_threshold_m)
        return hit_o, dh_o, above_o

    @staticmethod
    def _fill_from_profile(
        horizon: HorizonProfile,
        az: F64,
        exit_d: F64,
        el_rad: F64,
        ids: NDArray[np.int32],
        hdist: F64,
    ) -> None:
        """Silhouette FAR_HORIZON depuis un profil (en place, buffers (W, H))."""
        el = np.degrees(el_rad)
        hz_el = horizon.elevation_at(az)
        idx = np.searchsorted(horizon.azimuths_deg, np.mod(az, 360.0))
        idx = np.mod(idx, horizon.azimuths_deg.size)
        prev = np.mod(idx - 1, horizon.azimuths_deg.size)
        pick_prev = np.abs(
            (np.mod(az - horizon.azimuths_deg[prev] + 180.0, 360.0)) - 180.0
        ) < np.abs((np.mod(az - horizon.azimuths_deg[idx] + 180.0, 360.0)) - 180.0)
        hz_d = horizon.distances_m[np.where(pick_prev, prev, idx)]
        col_ok = (hz_el > NO_DATA_ELEVATION_DEG) & (hz_d > exit_d)
        far = (ids == SurfaceClass.SKY) & col_ok[:, None] & (el[None, :] <= hz_el[:, None])
        ids[far] = SurfaceClass.FAR_HORIZON
        hdist[:] = np.where(far, hz_d[:, None], hdist)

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
        drawn: list[tuple[int, PixelWindow, F64]] = []  # (id, fenêtre, normales) pour le contour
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
                rgb = self._object_rgb(obj, vp, spec, win, t, nx, ny, nz)
                c_sub = color[sub]
                c_sub[vis] = np.clip(rgb[vis], 0, 255).astype(np.uint8)
                color[sub] = c_sub
                drawn.append((SurfaceClass.OBJECT_BASE + i, win, np.stack([nx, ny, nz], -1)))
        if color is not None and self.style.object_outline < 1.0:
            for oid, win, nrm in drawn:
                self._outline(color, ids, oid, win, nrm)
        return PanoramaBuffers(spec, depth, ids, color, viewpoint_id=reference.viewpoint_id)

    def _object_rgb(
        self,
        obj: SceneObject,
        vp: Viewpoint,
        spec: PanoramaSpec,
        win: PixelWindow,
        t: F64,
        nx: F64,
        ny: F64,
        nz: F64,
    ) -> F64:
        """Couleur ombrée (rows, cols, 3) d'un objet dans sa fenêtre (cf. `RenderStyle`) :
        ambiante + ciel (plus clair côté soleil) + zénith + diffus lambertien, occlusion
        ambiante douce au pied, perspective atmosphérique selon la distance `t`."""
        st = self.style
        amb, sky, up, dif = st.object_light
        sun = self.light
        lam = np.clip(nx * sun[0] + ny * sun[1] + nz * sun[2], 0.0, 1.0)
        sh = math.hypot(float(sun[0]), float(sun[1]))
        side = (nx * sun[0] + ny * sun[1]) / sh if sh > 0 else np.zeros_like(nx)
        shade = amb + sky * (0.5 + 0.5 * side) + up * np.clip(nz, 0.0, 1.0) + dif * lam
        tf = np.where(np.isfinite(t), t, 0.0)
        if st.object_ao > 0 and obj.height > 0 and obj.base_z is not None:
            dz = np.sin(np.radians(spec.elevations()[win.rows]))[:, None]
            rel = np.clip((vp.eye_z + tf * dz - obj.base_z) / obj.height, 0.0, 1.0)
            shade = shade * (1.0 - st.object_ao * (1.0 - rel))
        rgb = hex_to_rgb(obj.color)[None, None, :] * shade[..., None]
        haze = (st.haze_max * (1.0 - np.exp(-tf / st.haze_distance_m)))[..., None]
        return np.asarray(rgb * (1 - haze) + np.array(st.haze_color) * haze, dtype=np.float64)

    def _outline(
        self,
        color: NDArray[np.uint8],
        ids: NDArray[np.int32],
        oid: int,
        win: PixelWindow,
        nrm: F64,
    ) -> None:
        """Contour fin (en place) : pixels de l'objet `oid` voisins (4-connexité) d'un autre
        identifiant (silhouette) ou d'une autre face (normales à plus de ~37°)."""
        sub = np.ix_(win.rows, win.cols)
        own = ids[sub] == oid
        if not own.any():
            return
        pad = np.pad(own, 1, constant_values=False)
        npad = np.pad(nrm, ((1, 1), (1, 1), (0, 0)))
        edge = np.zeros_like(own)
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nb = pad[1 + dr : 1 + dr + own.shape[0], 1 + dc : 1 + dc + own.shape[1]]
            nn = npad[1 + dr : 1 + dr + own.shape[0], 1 + dc : 1 + dc + own.shape[1]]
            edge |= ~nb | ((nrm * nn).sum(axis=-1) < 0.8)
        edge &= own
        c_sub = color[sub].astype(np.float64)
        c_sub[edge] *= self.style.object_outline
        color[sub] = np.clip(c_sub, 0, 255).astype(np.uint8)

    # ------------------------------------------------------------------ couleur
    def _terrain_color(
        self,
        scene: TerrainScene,
        vp: Viewpoint,
        spec: PanoramaSpec,
        ids: NDArray[np.int32],
        depth: NDArray[np.float32],
        hdist: F64,
        layer: NDArray[np.int8],
        dems: Sequence[Raster],
    ) -> NDArray[np.uint8]:
        """Couleur (H, W, 3) : ortho + ombrage (scène), hypsométrie + ombrage (lointain),
        perspective aérienne, liseré sur les lignes de crête (selon `self.style`)."""
        st = self.style
        H, W = ids.shape
        el = spec.elevations()
        if st.sky_exponential:
            t = (1.0 - np.exp(-np.clip(el, 0.0, None) / st.sky_scale_deg))[:, None, None]
        else:
            t = np.clip(el / st.sky_scale_deg, 0.0, 1.0)[:, None, None]
        sky_h, sky_z = np.array(st.sky_horizon), np.array(st.sky_zenith)
        sky = sky_h * (1 - t) + sky_z * t
        out = np.broadcast_to(sky, (H, W, 3)).copy()
        az_rad = np.radians(spec.azimuths())
        has_ortho = scene.ortho is not None and scene.ortho.data.ndim == 3
        sample = _sample_rgb_bilinear if st.ortho_bilinear else _sample_rgb
        mid = scene.mid_ortho
        if mid is not None and (mid.data.ndim != 3 or mid.data.shape[2] < 3):
            mid = None

        def hit_xy(
            mask: NDArray[np.bool_],
        ) -> tuple[NDArray[np.int64], NDArray[np.int64], F64, F64]:
            rr, cc = np.nonzero(mask)
            dh = hdist[rr, cc]
            return rr, cc, vp.x + dh * np.sin(az_rad[cc]), vp.y + dh * np.cos(az_rad[cc])

        terrain = (ids == SurfaceClass.NEAR_GROUND) | (ids == SurfaceClass.ABOVE_GROUND)
        if terrain.any():
            rr, cc, x, y = hit_xy(terrain)
            rgb = None
            if has_ortho:
                assert scene.ortho is not None
                rgb = sample(scene.ortho, x, y)
            hs = GridSampler(hillshade(scene.dsm, self.light))
            shade = hs.bilinear(x, y) if st.ortho_bilinear else hs.nearest(x, y)
            shade = np.nan_to_num(shade, nan=0.7)
            if rgb is None:
                base = np.where(
                    (ids[rr, cc] == SurfaceClass.ABOVE_GROUND)[:, None],
                    CLASS_COLORS[SurfaceClass.ABOVE_GROUND][None, :],
                    CLASS_COLORS[SurfaceClass.NEAR_GROUND][None, :],
                )
                rgb = base * (0.45 + 0.55 * shade)[:, None]
            else:
                if mid is not None:
                    # raccord vers l'ortho de l'anneau près du bord de la zone
                    assert scene.ortho is not None
                    zb = scene.ortho.bbox
                    band = max(min(st.mid_ortho_blend_m, 0.25 * min(zb.width, zb.height)), 1e-3)
                    e = np.minimum(
                        np.minimum(x - zb.xmin, zb.xmax - x), np.minimum(y - zb.ymin, zb.ymax - y)
                    )
                    near_edge = e < band
                    if near_edge.any():
                        m_rgb, m_w = _mid_ortho_sample(
                            mid, x[near_edge], y[near_edge], st.mid_ortho_fade_m, sample
                        )
                        b = (np.clip(1.0 - e[near_edge] / band, 0.0, 1.0) * m_w)[:, None]
                        rgb[near_edge] = (1 - b) * rgb[near_edge] + b * m_rgb
                rgb = rgb * (st.ortho_light[0] + st.ortho_light[1] * shade)[:, None]
                if st.ground_detail > 0:
                    d0, d1 = st.ground_detail_range_m
                    fade = np.clip((d1 - hdist[rr, cc]) / max(d1 - d0, 1e-6), 0.0, 1.0)
                    near = fade > 0
                    if near.any():
                        grain = ground_grain(x[near], y[near])
                        rgb[near] *= (1.0 + st.ground_detail * fade[near] * grain)[:, None]
            out[rr, cc] = rgb
        far = ids == SurfaceClass.FAR_HORIZON
        out[far] = CLASS_COLORS[SurfaceClass.FAR_HORIZON]
        ortho_mean = None
        if has_ortho:
            assert scene.ortho is not None
            ortho_mean = (
                np.asarray(scene.ortho.data[..., :3], dtype=np.float64).reshape(-1, 3).mean(axis=0)
            )
        b0, b1 = st.near_blend_m
        for k, dem in enumerate(dems):
            m = far & (layer == k + 1)
            if not m.any():
                continue
            rr, cc, x, y = hit_xy(m)
            g = GridSampler(dem)
            z = np.nan_to_num(g.bilinear(x, y), nan=0.0)
            hs = GridSampler(hillshade(dem, self.light))
            shade = hs.bilinear(x, y) if st.ortho_bilinear else hs.nearest(x, y)
            shade = np.nan_to_num(shade, nan=0.7)
            tint = hypsometric(z)
            if st.far_saturation != 1.0:
                gray = tint.mean(axis=1, keepdims=True)
                tint = gray + st.far_saturation * (tint - gray)
            light = st.far_light[0] + st.far_light[1] * shade
            if ortho_mean is not None:
                assert scene.ortho is not None
                # Raccord scène / anneaux : près de la scène, couleur de l'ortho (ou sa teinte
                # moyenne / une teinte paysagère hors emprise), puis hypsométrie au loin
                w = np.clip((hdist[rr, cc] - b0) / max(b1 - b0, 1.0), 0.0, 1.0)[:, None]
                fallback = (
                    0.5 * ortho_mean + 0.5 * hypsometric(np.asarray([0.0]))[0]
                    if st.natural_tint
                    else ortho_mean
                )
                in_ortho = _sample_rgb_inside(scene.ortho, x, y, fallback, sample)
                near_tint = fallback[None, :] if in_ortho is None else in_ortho
                tint = (1 - w) * near_tint + w * tint
                near_light = st.ortho_light[0] + st.ortho_light[1] * shade
                light = (1 - w[:, 0]) * near_light + w[:, 0] * light
            if mid is not None:
                # ortho basse résolution de l'anneau (ADR 0012), fondue au bord de son emprise
                m_rgb, m_w = _mid_ortho_sample(mid, x, y, st.mid_ortho_fade_m, sample)
                if m_w.any():
                    a = m_w[:, None]
                    tint = (1 - a) * tint + a * m_rgb
                    o_light = st.ortho_light[0] + st.ortho_light[1] * shade
                    light = (1 - m_w) * light + m_w * o_light
            out[rr, cc] = tint * light[:, None]
        # Perspective aérienne : brume croissante, plafonnée pour garder le relief lointain
        d = np.where(np.isfinite(depth), depth, 0.0).astype(np.float64)
        haze = (st.haze_max * (1.0 - np.exp(-d / st.haze_distance_m)))[..., None]
        out = out * (1 - haze) + np.array(st.haze_color)[None, None, :] * haze
        # Liseré de crête : le pixel du dessus est nettement plus lointain (ou du ciel)
        if st.crest_factor < 1.0:
            d_up = np.vstack([np.full((1, W), np.inf), depth[:-1]]).astype(np.float64)
            solid = ids != SurfaceClass.SKY
            crest = solid & (d_up > st.crest_ratio * np.where(solid, depth, np.inf))
            out[crest] *= st.crest_factor
        return np.clip(out, 0, 255).astype(np.uint8)


def _value_noise(x: F64, y: F64, cell: float, seed: int) -> F64:
    """Bruit de valeur 2D (interpolation lissée de valeurs pseudo-aléatoires aux nœuds d'une
    grille de pas `cell` m), dans [−1, 1], ancré aux coordonnées monde (reproductible)."""
    gx, gy = x / cell, y / cell
    ix, iy = np.floor(gx), np.floor(gy)
    fx, fy = gx - ix, gy - iy
    ux, uy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    ix, iy = ix.astype(np.int64), iy.astype(np.int64)

    def h(i: NDArray[np.int64], j: NDArray[np.int64]) -> F64:
        v = (i * 374761393 + j * 668265263 + seed * 2147483647) & 0xFFFFFFFF
        v = ((v ^ (v >> 13)) * 1274126177) & 0xFFFFFFFF
        v = v ^ (v >> 16)
        return np.asarray((v & 0xFFFF) / 32767.5 - 1.0, dtype=np.float64)

    a = h(ix, iy) * (1 - ux) + h(ix + 1, iy) * ux
    b = h(ix, iy + 1) * (1 - ux) + h(ix + 1, iy + 1) * ux
    return np.asarray(a * (1 - uy) + b * uy, dtype=np.float64)


def ground_grain(x: F64, y: F64) -> F64:
    """Grain de sol (≈ écart-type 0,5) : somme d'octaves de bruit de 5 cm à 1 m."""
    out = np.zeros_like(x, dtype=np.float64)
    for k, (cell, w) in enumerate(((0.05, 0.45), (0.15, 0.35), (0.4, 0.3), (1.0, 0.25))):
        # décalage par octave : pas d'alignement des grilles
        out += w * _value_noise(x + 17.3 * k, y - 9.1 * k, cell, k + 1)
    return out


def hypsometric(z: F64) -> F64:
    """Teinte par altitude (m) : vert (plaine), ocre (moyenne montagne), gris clair (crêtes)."""
    stops = np.array([0.0, 400.0, 1200.0, 2000.0, 2700.0, 3500.0])
    cols = np.array(
        [
            [110.0, 140.0, 90.0],
            [95.0, 125.0, 80.0],
            [120.0, 120.0, 85.0],
            [135.0, 125.0, 110.0],
            [175.0, 172.0, 168.0],
            [230.0, 232.0, 235.0],
        ]
    )
    return np.stack([np.interp(z, stops, cols[:, i]) for i in range(3)], axis=-1)


def _sample_rgb_inside(
    ortho: Raster,
    x: F64,
    y: F64,
    fallback: F64 | None = None,
    sample: Callable[[Raster, F64, F64], F64 | None] | None = None,
) -> F64 | None:
    """Couleur de l'ortho là où elle existe (`fallback`, défaut la moyenne, ailleurs) ;
    `None` si aucun point n'est dans l'emprise."""
    r, c = ortho.transform.xy_to_rc(x, y)
    rows, cols = ortho.shape
    inside = (r >= -0.5) & (r <= rows - 0.5) & (c >= -0.5) & (c <= cols - 0.5)
    if not inside.any():
        return None
    if fallback is None:
        fallback = np.asarray(ortho.data[..., :3], dtype=np.float64).reshape(-1, 3).mean(axis=0)
    rgb = np.broadcast_to(fallback, (x.size, 3)).copy()
    fn = sample or _sample_rgb
    rgb[inside] = np.asarray(fn(ortho, x[inside], y[inside]), dtype=np.float64)
    return rgb


def _mid_ortho_sample(
    ortho: Raster,
    x: F64,
    y: F64,
    fade_m: float,
    sample: Callable[[Raster, F64, F64], F64 | None],
) -> tuple[F64, F64]:
    """(couleur (N, 3), poids (N,)) de l'ortho d'anneau : poids 1 à l'intérieur, fondu
    linéaire sur `fade_m` vers le bord de l'emprise, 0 dehors ou sur NaN."""
    bb = ortho.bbox
    e = np.minimum(np.minimum(x - bb.xmin, bb.xmax - x), np.minimum(y - bb.ymin, bb.ymax - y))
    w = np.clip(e / max(fade_m, 1e-3), 0.0, 1.0)
    rgb = np.zeros((x.size, 3))
    ok = w > 0
    if ok.any():
        vals = np.asarray(sample(ortho, x[ok], y[ok]), dtype=np.float64)
        bad = ~np.isfinite(vals).all(axis=1)
        vals[bad] = 0.0
        rgb[ok] = vals
        w_ok = w[ok]
        w_ok[bad] = 0.0
        w[ok] = w_ok
    return rgb, w


def _sample_rgb(ortho: Raster, x: F64, y: F64) -> F64 | None:
    r, c = ortho.transform.xy_to_rc(x, y)
    rows, cols = ortho.shape
    ri = np.clip(np.rint(r), 0, rows - 1).astype(np.int64)
    ci = np.clip(np.rint(c), 0, cols - 1).astype(np.int64)
    return np.asarray(ortho.data[ri, ci, :3], dtype=np.float64)


def _sample_rgb_bilinear(ortho: Raster, x: F64, y: F64) -> F64 | None:
    """Ortho interpolée bilinéairement (bords prolongés) : pas de gros pixels au premier plan."""
    r, c = ortho.transform.xy_to_rc(x, y)
    rows, cols = ortho.shape
    r = np.clip(r, 0.0, rows - 1.0)
    c = np.clip(c, 0.0, cols - 1.0)
    r0 = np.minimum(np.floor(r).astype(np.int64), max(rows - 2, 0))
    c0 = np.minimum(np.floor(c).astype(np.int64), max(cols - 2, 0))
    r1 = np.minimum(r0 + 1, rows - 1)
    c1 = np.minimum(c0 + 1, cols - 1)
    fr = (r - r0)[:, None]
    fc = (c - c0)[:, None]
    d = ortho.data
    v00 = d[r0, c0, :3].astype(np.float64)
    v01 = d[r0, c1, :3].astype(np.float64)
    v10 = d[r1, c0, :3].astype(np.float64)
    v11 = d[r1, c1, :3].astype(np.float64)
    top = v00 * (1 - fc) + v01 * fc
    bot = v10 * (1 - fc) + v11 * fc
    return np.asarray(top * (1 - fr) + bot * fr, dtype=np.float64)
