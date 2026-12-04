"""Fournisseurs Géoplateforme : altimétrie (LiDAR HD, RGE ALTI, repli Copernicus) et ortho.

Implémente `ElevationProvider` et `OrthoProvider` de `vueterrain.domain.protocols`.

Grille de sortie : grille native IGN alignée contenant `bbox.snap(resolution)` (ADR 0005) ;
altitudes float32, NaN = nodata ; `Raster.provenance` décrit chaque source réellement utilisée,
les replis et la fraction de nodata mesurée.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import numpy as np
from numpy.typing import NDArray

from vueterrain.acquisition.blend import fill_with_blend, needed_mask
from vueterrain.acquisition.cache import DiskCache
from vueterrain.acquisition.copernicus import CopernicusProvider, DatasetOpener
from vueterrain.acquisition.grid import (
    Grid,
    make_grid,
    reduce_max,
    resample_bilinear,
    subdivide,
)
from vueterrain.acquisition.http import AcquisitionError, HttpClient, default_client
from vueterrain.acquisition.nodata import dilation_px, mask_coarse, mask_native
from vueterrain.acquisition.sources import Need, Sources, load_sources
from vueterrain.acquisition.wms import WmsFetcher
from vueterrain.domain import Bbox, GeoTransform, Provenance, Raster, SurfaceKind

IGN_SOURCE = "IGN Géoplateforme WMS-R"
FAR_FILL_THRESHOLD = (
    0.001  # au-delà de 0,1 % de trous, le repli Copernicus comble le relief lointain
)
MIN_NON_BLANK = 0.9  # part minimale de pixels non vides/blancs d'une ortho (critère du scout)

ProgressFn = Callable[[float], None]


def non_blank_mask(rgb: NDArray[np.uint8]) -> NDArray[np.bool_]:
    """Pixels utiles : ni blancs (min >= 250) ni noirs (max <= 5)."""
    return ~((rgb.min(axis=2) >= 250) | (rgb.max(axis=2) <= 5))


class _Context:
    def __init__(
        self, sources: Sources | None, client: HttpClient | None, cache: DiskCache | None
    ) -> None:
        self.sources = sources or load_sources()
        self.client = client or default_client()
        self.cache = cache or DiskCache()
        self.fetcher = WmsFetcher(self.client, self.cache)

    def prov(
        self,
        need: Need,
        resolution: float,
        *,
        layer: str | None = None,
        fallback: bool = False,
        nodata_fraction: float = 0.0,
        notes: tuple[str, ...] = (),
    ) -> Provenance:
        return Provenance(
            source=IGN_SOURCE,
            layer=layer or need.layer or "",
            url=need.url,
            resolution=resolution,
            license=need.license,
            attribution=need.attribution,
            fallback_used=fallback,
            nodata_fraction=nodata_fraction,
            notes=notes,
        )


class GeoplateformeElevationProvider:
    """MNT/MNS LiDAR HD 0,5 m avec repli RGE ALTI ; relief lointain RGE ALTI + Copernicus."""

    def __init__(
        self,
        sources: Sources | None = None,
        client: HttpClient | None = None,
        cache: DiskCache | None = None,
        use_geotiff: bool = False,
        copernicus_opener: DatasetOpener | None = None,
    ) -> None:
        """Fournisseur altimétrique ; `use_geotiff` demande le GeoTIFF au lieu du BIL."""
        self._ctx = _Context(sources, client, cache)
        self.use_geotiff = use_geotiff
        self._copernicus_opener = copernicus_opener

    @property
    def client(self) -> HttpClient:
        """Client HTTP utilisé par le fournisseur."""
        return self._ctx.client

    @property
    def cache(self) -> DiskCache:
        """Cache disque utilisé par le fournisseur."""
        return self._ctx.cache

    # ------------------------------------------------------------------ API publique
    def get_elevation(
        self,
        bbox: Bbox,
        resolution: float,
        kind: SurfaceKind,
        progress: ProgressFn | None = None,
    ) -> Raster:
        """MNT, MNS ou relief lointain (`kind`) sur `bbox.snap(resolution)`, avec replis."""
        if kind == SurfaceKind.ORTHO:
            raise ValueError("SurfaceKind.ORTHO : utiliser GeoplateformeOrthoProvider")
        if kind == SurfaceKind.FAR_DEM:
            return self.get_far_dem(bbox, resolution, progress)
        grid = make_grid(bbox, resolution)
        if kind == SurfaceKind.DTM:
            data, provs = self._dtm(grid, progress)
        else:
            data, provs = self._dsm(grid, progress)
        return Raster(data, grid.transform, self._crs("dtm_near"), tuple(provs))

    def get_far_dem(
        self, bbox: Bbox, resolution: float | None = None, progress: ProgressFn | None = None
    ) -> Raster:
        """RGE ALTI grossier tuilé ; trous (hors France, mer) comblés par Copernicus GLO-30."""
        ctx = self._ctx
        need = ctx.sources.need("far_dem")
        res = resolution or need.requested_resolution_m or need.native_res
        rule = need.nodata_rule
        assert rule is not None
        grid = make_grid(bbox, res)
        notes: list[str] = []
        provs: list[Provenance] = []
        arr: NDArray[np.float32] | None = None
        try:
            src_res, qnote = self._source_res(grid.bounds)
            if qnote:
                notes.append(qnote)
            n = dilation_px(src_res, res, rule.dilate_px)
            raw = ctx.fetcher.fetch_elevation(
                need, grid, use_geotiff=self.use_geotiff, progress=progress
            )
            arr = mask_coarse(raw, rule, n)
            notes.append(
                f"requête grossière {res:g} m : seuils + dilatation de {n} px "
                f"(source {src_res if src_res else 'inconnue'} m)"
            )
        except AcquisitionError as e:
            notes.append(f"RGE ALTI indisponible : {e}")
        nf = float(np.isnan(arr).mean()) if arr is not None else 1.0
        rge_prov = ctx.prov(need, res, nodata_fraction=nf, notes=tuple(notes))
        if arr is not None:
            provs.append(rge_prov)
        if arr is None or nf > FAR_FILL_THRESHOLD:
            cop_need = ctx.sources.need("far_dem_fallback")
            try:
                cop, cprov, _ = CopernicusProvider(
                    cop_need, ctx.client, self._copernicus_opener, ctx.cache
                ).read(grid)
                if arr is None:
                    arr = cop
                else:
                    holes = np.isnan(arr)
                    arr = arr.copy()
                    arr[holes] = cop[holes]
                nf2 = float(np.isnan(arr).mean())
                provs.append(
                    replace(
                        cprov,
                        nodata_fraction=nf2,
                        notes=cprov.notes
                        + (f"comble {nf:.2%} de trous RGE ALTI ; reste {nf2:.2%} sans donnée",),
                    )
                )
            except AcquisitionError as e:
                provs.append(
                    ctx.prov(
                        cop_need,
                        cop_need.native_res,
                        fallback=True,
                        nodata_fraction=nf,
                        notes=(f"repli Copernicus impossible : {e}",),
                    )
                )
        if arr is None:
            raise AcquisitionError("relief lointain indisponible (RGE ALTI et Copernicus en échec)")
        return Raster(arr, grid.transform, self._crs("far_dem"), tuple(provs))

    # ------------------------------------------------------------------ interne
    def _crs(self, need_name: str) -> str:
        need = self._ctx.sources.need(need_name)
        return need.crs_override or need.crs or "EPSG:2154"

    def _source_res(self, bounds: tuple[float, float, float, float]) -> tuple[float | None, str]:
        """Résolution source locale de RGE ALTI via le WFS qualité (None si indisponible)."""
        ctx = self._ctx
        try:
            res = ctx.fetcher.source_resolution(ctx.sources.wfs_service("rgealti_quality"), bounds)
        except (AcquisitionError, KeyError) as e:
            return (
                None,
                f"résolution source RGE ALTI inconnue (WFS qualité : {e}) : dilatation prudente",
            )
        if res is None:
            return None, "WFS qualité sans résolution : dilatation prudente"
        return res, ""

    def _lidar(
        self, need_name: str, grid: Grid, progress: ProgressFn | None
    ) -> tuple[NDArray[np.float32] | None, Provenance]:
        """LiDAR HD sur `grid` ; (None, prov) s'il n'y a aucune dalle."""
        ctx = self._ctx
        need = ctx.sources.need(need_name)
        rule = need.nodata_rule
        assert rule is not None
        notes: list[str] = []
        try:
            cov = ctx.fetcher.lidar_coverage(ctx.sources.wfs_service("lidar_hd_index"), grid.bounds)
            if cov.n_tiles == 0:
                return None, ctx.prov(
                    need,
                    need.native_res,
                    fallback=True,
                    nodata_fraction=1.0,
                    notes=("aucune dalle LiDAR HD sur l'emprise (index WFS : 0 entité)",),
                )
            notes.append(
                f"index WFS : {cov.n_tiles} dalle(s) ({', '.join(cov.tiles)}), "
                f"couverture {cov.fraction:.0%}"
            )
        except (AcquisitionError, KeyError) as e:
            notes.append(f"index WFS indisponible ({e}) : couverture mesurée après téléchargement")
        raw = ctx.fetcher.fetch_elevation(
            need, grid, use_geotiff=self.use_geotiff, progress=progress
        )
        if abs(grid.res - need.native_res) < 1e-9:
            data = mask_native(raw, rule)
            notes.append(
                f"grille native {grid.res:g} m : masque par égalité exacte à {rule.value:g}"
            )
        else:
            n = dilation_px(need.native_res, grid.res, rule.dilate_px)
            data = mask_coarse(raw, rule, n)
            notes.append(f"requête non native ({grid.res:g} m) : seuils + dilatation de {n} px")
        nf = float(np.isnan(data).mean())
        return data, ctx.prov(need, need.native_res, nodata_fraction=nf, notes=tuple(notes))

    def _rgealti_on_grid(
        self, grid: Grid, mask: NDArray[np.bool_] | None, progress: ProgressFn | None
    ) -> tuple[NDArray[np.float32], Provenance]:
        """RGE ALTI sur `grid` (rééchantillonnage bilinéaire si `grid.res` < résolution native)."""
        ctx = self._ctx
        need = ctx.sources.need("dtm_fallback")
        rule = need.nodata_rule
        assert rule is not None
        fetch_res = max(grid.res, need.native_res)
        same = abs(fetch_res - grid.res) < 1e-9
        fgrid = grid if same else make_grid(grid.bbox.buffer(fetch_res), fetch_res)
        src_res, qnote = self._source_res(fgrid.bounds)
        n = dilation_px(src_res, fetch_res, rule.dilate_px)
        raw = ctx.fetcher.fetch_elevation(
            need, fgrid, use_geotiff=self.use_geotiff, progress=progress
        )
        arr = mask_coarse(raw, rule, n)
        notes = [
            f"RGE ALTI {fetch_res:g} m, résolution source {src_res if src_res else 'inconnue'} m : "
            f"seuils + dilatation de {n} px"
        ]
        if qnote:
            notes.append(qnote)
        if same:
            out = arr
        else:
            out = resample_bilinear(Raster(arr, fgrid.transform), grid, mask)
            notes.append(f"rééchantillonné en bilinéaire de {fetch_res:g} m à {grid.res:g} m")
        return out, ctx.prov(
            need,
            src_res or fetch_res,
            fallback=True,
            nodata_fraction=float(np.isnan(out[mask] if mask is not None else out).mean()),
            notes=tuple(notes),
        )

    def _dtm(
        self, grid: Grid, progress: ProgressFn | None
    ) -> tuple[NDArray[np.float32], list[Provenance]]:
        lidar, lprov = self._lidar("dtm_near", grid, progress)
        if lidar is not None and lprov.nodata_fraction == 0.0:
            return lidar, [lprov]
        if lidar is None:
            rge, rprov = self._rgealti_on_grid(grid, None, progress)
            note = "repli RGE ALTI sur toute l'emprise (pas de LiDAR HD)"
            return rge, [replace(rprov, notes=rprov.notes + (note,))]
        holes = np.isnan(lidar)
        need_mask = needed_mask(holes, grid.res) if not holes.all() else None
        rge, rprov = self._rgealti_on_grid(grid, need_mask, progress)
        out, info = fill_with_blend(lidar, rge, grid.res)
        remaining = float(np.isnan(out).mean())
        note = (
            f"{lprov.nodata_fraction:.2%} de trous LiDAR HD comblés par RGE ALTI "
            f"(bilinéaire, uniquement dans les trous ; pixels LiDAR valides inchangés) ; "
            f"reste {remaining:.2%} sans donnée ; {info.note()}"
        )
        return out, [
            replace(lprov, fallback_used=True, notes=lprov.notes + (note,)),
            replace(rprov, nodata_fraction=remaining, notes=rprov.notes + (note,)),
        ]

    def _lidar_max(
        self, need_name: str, grid: Grid, factor: int, progress: ProgressFn | None
    ) -> tuple[NDArray[np.float32] | None, Provenance]:
        """LiDAR sur `grid` ; si `factor` > 1, téléchargé à `grid.res / factor` puis réduit par
        MAXIMUM de blocs (le WMS moyenne la canopée : −35 % de hauteur à 5 m, ADR 0006)."""
        if factor <= 1:
            return self._lidar(need_name, grid, progress)
        fine, prov = self._lidar(need_name, subdivide(grid, factor), progress)
        if fine is None:
            return None, prov
        out = reduce_max(fine, factor)
        note = (
            f"téléchargé à {grid.res / factor:g} m puis réduit à {grid.res:g} m par maximum de "
            f"blocs {factor}x{factor} (conserve la canopée pour l'occlusion)"
        )
        return out, replace(
            prov, nodata_fraction=float(np.isnan(out).mean()), notes=prov.notes + (note,)
        )

    def get_mid_dem(
        self,
        bbox: Bbox,
        resolution: float = 5.0,
        surface: str = "dsm",
        progress: ProgressFn | None = None,
        fine_resolution: float = 1.0,
    ) -> Raster:
        """DEM intermédiaire (anneau 0,1–quelques km) sur la grille alignée de `bbox`.

        `surface="dsm"` : MNS LiDAR HD (haies, bois), trous comblés par RGE ALTI (sol nu, signalé).
        Hors couverture LiDAR : RGE ALTI entier (« sursol inconnu »). `"dtm"` : MNT.
        """
        if surface not in ("dsm", "dtm"):
            raise ValueError("surface doit valoir 'dsm' ou 'dtm'")
        grid = make_grid(bbox, resolution)
        if surface == "dtm":
            data, provs = self._dtm(grid, progress)
        else:
            factor = max(1, int(round(resolution / fine_resolution)))
            data, provs = self._dsm(grid, progress, factor)
        return Raster(data, grid.transform, self._crs("dtm_near"), tuple(provs))

    def _dsm(
        self, grid: Grid, progress: ProgressFn | None, factor: int = 1
    ) -> tuple[NDArray[np.float32], list[Provenance]]:
        dsm, sprov = self._lidar_max("dsm_near", grid, factor, progress)
        if dsm is not None and sprov.nodata_fraction == 0.0:
            return dsm, [sprov]
        dtm, dprovs = self._dtm(grid, progress)
        if dsm is None:
            warn = "MNS absent : MNT retourné à la place, sursol inconnu (MNH = 0)"
            return dtm.copy(), [replace(sprov, notes=sprov.notes + (warn,)), *dprovs]
        holes = np.isnan(dsm)
        out = dsm.copy()
        out[holes] = dtm[holes]
        warn = (
            f"{sprov.nodata_fraction:.2%} du MNS absent, remplacé par le MNT "
            "(sursol inconnu à ces endroits)"
        )
        return out, [replace(sprov, fallback_used=True, notes=sprov.notes + (warn,)), *dprovs]


class GeoplateformeOrthoProvider:
    """Ortho RGB uint8 20 cm ; repli Ortho-Express si l'image est vide ou blanche."""

    def __init__(
        self,
        sources: Sources | None = None,
        client: HttpClient | None = None,
        cache: DiskCache | None = None,
    ) -> None:
        """Fournisseur de l'ortho ; mêmes dépendances par défaut que l'altimétrie."""
        self._ctx = _Context(sources, client, cache)

    def get_ortho(
        self, bbox: Bbox, resolution: float | None = None, progress: ProgressFn | None = None
    ) -> Raster:
        """Ortho RGB sur `bbox` ; repli Ortho-Express si moins de 90 % de pixels utiles."""
        ctx = self._ctx
        need = ctx.sources.need("ortho")
        res = resolution or need.requested_resolution_m or need.native_res
        grid = make_grid(bbox, res, offset=0.0)  # = bbox.snap(res)
        assert need.layer
        rgb = ctx.fetcher.fetch_rgb(need, need.layer, grid, progress)
        good = non_blank_mask(rgb)
        frac = float(good.mean())
        notes = [f"{frac:.1%} de pixels non vides"]
        provs = [ctx.prov(need, res, nodata_fraction=1.0 - frac, notes=tuple(notes))]
        if frac < MIN_NON_BLANK:
            fb = ctx.sources.need("ortho_fallback")
            assert fb.layer
            alt = ctx.fetcher.fetch_rgb(fb, fb.layer, grid, progress)
            alt_good = non_blank_mask(alt)
            alt_frac = float(alt_good.mean())
            if alt_frac > frac:
                use_alt = ~good & alt_good
                rgb = rgb.copy()
                rgb[use_alt] = alt[use_alt]
                final = float((good | alt_good).mean())
                provs[0] = replace(
                    provs[0],
                    fallback_used=True,
                    notes=(f"{frac:.1%} de pixels non vides : repli {fb.layer} utilisé",),
                )
                provs.append(
                    ctx.prov(
                        fb,
                        res,
                        layer=fb.layer,
                        fallback=True,
                        nodata_fraction=1.0 - final,
                        notes=(f"{alt_frac:.1%} non vide ; comble les zones vides de l'ortho",),
                    )
                )
            else:
                provs[0] = replace(
                    provs[0],
                    notes=(
                        f"{frac:.1%} non vide ; repli {fb.layer} pas meilleur "
                        f"({alt_frac:.1%}), ortho principale conservée",
                    ),
                )
        return Raster(rgb, GeoTransform(grid.x0, grid.y0, grid.res), "EPSG:2154", tuple(provs))
