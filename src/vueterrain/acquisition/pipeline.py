"""Assemblage de haut niveau : MNT + MNS + ortho + relief lointain + repère local."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage

from vueterrain.acquisition.cache import DiskCache
from vueterrain.acquisition.geoplateforme import (
    GeoplateformeElevationProvider,
    GeoplateformeOrthoProvider,
)
from vueterrain.acquisition.http import (
    AcquisitionError,
    HttpClient,
    NetworkUnavailableError,
    default_client,
)
from vueterrain.acquisition.panoramax import Panoramax360, find_nearest_360
from vueterrain.acquisition.sources import Sources, load_sources
from vueterrain.domain import Bbox, LocalFrame, Raster, SurfaceKind, TerrainScene

ProgressCallback = Callable[[str, float], None]

DEFAULT_FAR_RADIUS_M = 100_000.0
FAR_FINE_LIMIT_M = 50_000.0  # au-delà, pas de 50 m au lieu de 25 m
DEFAULT_MID_RADIUS_M = 2_000.0
DEFAULT_MID_RESOLUTION = 5.0
DEFAULT_MID_ORTHO_RESOLUTION = 2.0  # m/px (ADR 0012)
MID_ORTHO_MAX_SIDE_PX = 2500  # au-delà, la résolution est dégradée (anneau de grande zone)
MAX_FILL_FRACTION = 0.5  # au-delà, on ne comble pas : la scène serait fictive


@dataclass(slots=True)
class AcquisitionResult:
    """Résultat de `acquire` : scène, avertissements, photos Panoramax, hôtes et cache utilisés."""

    scene: TerrainScene
    warnings: list[str] = field(default_factory=list)
    panoramax: dict[int, Panoramax360 | None] = field(default_factory=dict)
    hosts_contacted: set[str] = field(default_factory=set)
    cache_hits: int = 0
    cache_misses: int = 0


def fill_nearest(data: NDArray[np.float32]) -> tuple[NDArray[np.float32], int]:
    """Comble les NaN par le plus proche voisin valide ; retourne (données, nb de pixels)."""
    nan = np.isnan(data)
    n = int(nan.sum())
    if n == 0 or n == data.size:
        return data, 0
    idx = ndimage.distance_transform_edt(nan, return_distances=False, return_indices=True)
    return data[tuple(idx)].astype(np.float32), n


def _complete(raster: Raster, label: str, warnings: list[str]) -> Raster:
    """Comble les trous résiduels (plus proche voisin) et le consigne dans la provenance."""
    nf = raster.nodata_fraction()
    if nf == 0:
        return raster
    if nf > MAX_FILL_FRACTION:
        warnings.append(f"{label} : {nf:.0%} sans donnée, non comblé")
        return raster
    data, n = fill_nearest(raster.data.astype(np.float32))
    msg = f"{label} : {n} px résiduels ({nf:.2%}) comblés par plus proche voisin"
    warnings.append(msg)
    prov = raster.provenance
    if prov:
        prov = (*prov[:-1], replace(prov[-1], fallback_used=True, notes=prov[-1].notes + (msg,)))
    return Raster(data, raster.transform, raster.crs, prov)


def acquire(
    bbox: Bbox,
    viewpoints_xy: Sequence[tuple[float, float]] = (),
    far_radius_m: float = DEFAULT_FAR_RADIUS_M,
    progress: ProgressCallback | None = None,
    *,
    resolution: float | None = None,
    ortho_resolution: float | None = None,
    far_resolution: float | None = None,
    with_ortho: bool = True,
    with_panoramax: bool = False,
    panoramax_radius_m: float = 10_000.0,
    mid_radius_m: float = DEFAULT_MID_RADIUS_M,
    mid_resolution: float = DEFAULT_MID_RESOLUTION,
    mid_surface: str = "dsm",
    with_mid_ortho: bool = True,
    mid_ortho_resolution: float = DEFAULT_MID_ORTHO_RESOLUTION,
    sources: Sources | None = None,
    client: HttpClient | None = None,
    cache: DiskCache | None = None,
) -> AcquisitionResult:
    """Télécharge et assemble la scène ; `progress(étape, fraction 0..1)` est optionnel."""
    sources = sources or load_sources()
    client = client or default_client()
    cache = cache or DiskCache()
    elev = GeoplateformeElevationProvider(sources, client, cache)
    ortho = GeoplateformeOrthoProvider(sources, client, cache)
    warnings: list[str] = []
    h0, m0 = cache.stats.hits, cache.stats.misses
    j0 = len(client.requests)  # hôtes/compteurs : delta de cet appel uniquement

    def step(name: str, lo: float, hi: float) -> Callable[[float], None]:
        def cb(frac: float) -> None:
            if progress:
                progress(name, lo + (hi - lo) * frac)

        return cb

    if progress:
        progress("démarrage", 0.0)
    res = resolution or sources.need("dtm_near").native_res
    dtm = elev.get_elevation(bbox, res, SurfaceKind.DTM, step("MNT", 0.0, 0.25))
    dsm = elev.get_elevation(bbox, res, SurfaceKind.DSM, step("MNS", 0.25, 0.45))
    for r in (dtm, dsm):
        for p in r.provenance:
            if p.fallback_used:
                warnings.extend(p.notes[-1:])
    dtm = _complete(dtm, "MNT", warnings)
    dsm = _complete(dsm, "MNS", warnings)
    # MNS < MNT n'a pas de sens physique : le MNH est borné à 0 par le domaine ; on laisse tel quel
    if progress:
        progress("MNS", 0.45)

    ortho_r: Raster | None = None
    if with_ortho:
        ortho_r = ortho.get_ortho(bbox, ortho_resolution, step("ortho", 0.45, 0.55))
        warnings.extend(n for p in ortho_r.provenance if p.fallback_used for n in p.notes[-1:])

    mid: tuple[Raster, ...] = ()
    if mid_radius_m > 0:
        try:
            m = elev.get_mid_dem(
                bbox.buffer(mid_radius_m),
                mid_resolution,
                mid_surface,
                step("relief intermédiaire", 0.55, 0.75),
            )
        except AcquisitionError as e:
            warnings.append(f"relief intermédiaire indisponible : {e}")
        else:
            m = _complete(m, "relief intermédiaire", warnings)
            mid = (m,)
            notes = [n for p in m.provenance for n in p.notes]
            if any("sursol inconnu" in n for n in notes) and mid_surface == "dsm":
                warnings.append(
                    "anneau intermédiaire sans sursol (MNS LiDAR HD absent ou partiel : "
                    "sol nu RGE ALTI dans les trous, pas de haies ni de bois)"
                )
            warnings.extend(n for p in m.provenance if p.fallback_used for n in p.notes[-1:])

    mid_ortho: Raster | None = None
    if mid_radius_m > 0 and with_ortho and with_mid_ortho:
        ring = bbox.buffer(mid_radius_m)
        # même couche/fournisseur que l'ortho de la zone ; résolution plafonnée à ~2500 px de côté
        side = max(ring.width, ring.height)
        mres = max(mid_ortho_resolution, float(np.ceil(side / MID_ORTHO_MAX_SIDE_PX)))
        try:
            mid_ortho = ortho.get_ortho(ring, mres, step("ortho intermédiaire", 0.75, 0.82))
        except AcquisitionError as e:
            warnings.append(f"ortho de l'anneau intermédiaire indisponible : {e}")
        else:
            warnings.extend(
                n for p in mid_ortho.provenance if p.fallback_used for n in p.notes[-1:]
            )

    far_r: Raster | None = None
    if far_radius_m > 0:
        fb = bbox.buffer(far_radius_m)
        for x, y in viewpoints_xy:
            fb = Bbox(
                min(fb.xmin, x - far_radius_m),
                min(fb.ymin, y - far_radius_m),
                max(fb.xmax, x + far_radius_m),
                max(fb.ymax, y + far_radius_m),
                fb.crs,
            )
        try:
            far_res = far_resolution or (25.0 if far_radius_m <= FAR_FINE_LIMIT_M else 50.0)
            far_r = elev.get_far_dem(fb, far_res, step("relief lointain", 0.75, 0.95))
        except AcquisitionError as e:
            warnings.append(f"relief lointain indisponible : {e}")
        else:
            warnings.extend(n for p in far_r.provenance if p.fallback_used for n in p.notes[-1:])

    pano: dict[int, Panoramax360 | None] = {}
    if with_panoramax:
        for i, (x, y) in enumerate(viewpoints_xy):
            try:
                pano[i] = find_nearest_360(
                    x,
                    y,
                    panoramax_radius_m,
                    client=client,
                    cache=cache,
                    sources=sources,
                    warnings=warnings,
                )
            except NetworkUnavailableError as e:
                warnings.append(f"Panoramax : {e}")
                break  # réseau absent : inutile de réessayer pour les autres points de vue
            except AcquisitionError as e:
                pano[i] = None
                warnings.append(f"Panoramax : {e}")

    warnings = list(dict.fromkeys(warnings))  # sans doublon (le MNS reprend les notes du MNT)
    zdata = dtm.data.astype(np.float32)
    zmin = float(np.nanmin(zdata)) if not np.isnan(zdata).all() else 0.0
    frame = LocalFrame.from_bbox(bbox, origin_z=float(np.floor(zmin)))
    scene = TerrainScene(
        bbox,
        dtm,
        dsm,
        frame,
        far_dem=far_r,
        ortho=ortho_r,
        mid_dems=mid,
        mid_ortho=mid_ortho,
        warnings=tuple(warnings),
    )
    if progress:
        progress("terminé", 1.0)
    return AcquisitionResult(
        scene,
        warnings,
        pano,
        client.hosts_contacted(j0),
        cache.stats.hits - h0,
        cache.stats.misses - m0,
    )


def acquire_scene(
    bbox: Bbox,
    viewpoints_xy: Sequence[tuple[float, float]] = (),
    far_radius_m: float = DEFAULT_FAR_RADIUS_M,
    progress: ProgressCallback | None = None,
    **kwargs: object,
) -> TerrainScene:
    """Variante courte de `acquire` : retourne seulement la `TerrainScene`."""
    return acquire(bbox, viewpoints_xy, far_radius_m, progress, **kwargs).scene  # type: ignore[arg-type]
