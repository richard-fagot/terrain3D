"""Protocoles (interfaces) entre modules. Les implémentations vivent hors de `domain/`.

Toute implémentation doit respecter les conventions de `domain` (L93, NaN = nodata,
azimut horaire depuis le nord, panorama colonne 0 = nord).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol, runtime_checkable

from numpy.typing import ArrayLike

from vueterrain.domain.geometry import Bbox
from vueterrain.domain.impact import (
    HeatmapResult,
    HorizonProfile,
    ImpactParams,
    ObjectMetrics,
)
from vueterrain.domain.objects import SceneObject
from vueterrain.domain.panorama import PanoramaBuffers, PanoramaSpec
from vueterrain.domain.raster import Raster, SurfaceKind
from vueterrain.domain.scene import TerrainScene
from vueterrain.domain.viewpoint import Viewpoint

ProgressCallback = Callable[[str, float], None]  # (étape, fraction 0..1)


@runtime_checkable
class ElevationProvider(Protocol):
    """Fournit un raster d'altitude float32 (NaN = nodata) en EPSG:2154.

    Le raster retourné couvre au moins `bbox.snap(resolution)` au pas `resolution`
    (`raster.bbox ⊇ bbox.snap(resolution)`). Pour l'altimétrie IGN, la grille native a ses bords
    en (n + ½)·res : le raster peut donc déborder d'un pixel par axe (ADR 0005).
    `Raster.provenance` décrit la/les source(s) effectivement utilisées (replis inclus).
    """

    def get_elevation(self, bbox: Bbox, resolution: float, kind: SurfaceKind) -> Raster:
        """Altimétrie `kind` sur `bbox` au pas `resolution` (voir la classe)."""


@runtime_checkable
class OrthoProvider(Protocol):
    """Fournit une orthophoto RGB uint8 (rows, cols, 3) en EPSG:2154."""

    def get_ortho(self, bbox: Bbox, resolution: float) -> Raster:
        """Orthophoto RGB sur `bbox` au pas `resolution`."""


@runtime_checkable
class HorizonComputer(Protocol):
    """Calcule le profil d'horizon d'un point de vue à partir d'un MNT."""

    def compute(
        self,
        dem: Raster,
        viewpoint: Viewpoint,
        az_step_deg: float = 0.1,
        max_distance_m: float = 50_000.0,
        min_distance_m: ArrayLike = 0.0,
    ) -> HorizonProfile:
        """`min_distance_m` (scalaire ou un par azimut) : ignore la zone proche déjà rendue."""
        ...


@runtime_checkable
class PanoramaRenderer(Protocol):
    """Rendu panoramique depuis `viewpoint` (ground_z renseigné).

    `objects` vide => rendu de référence. L'objet d'index i a l'ID OBJECT_BASE + i.
    `horizon` optionnel : utilisé pour remplir le fond (FAR_HORIZON) au-delà de la scène.
    """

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
        """`far_dems` : cascade lointaine explicite ; défaut `(*scene.mid_dems, scene.far_dem)`."""
        ...

    def composite_objects(
        self,
        reference: PanoramaBuffers,
        scene: TerrainScene,
        viewpoint: Viewpoint,
        objects: Sequence[SceneObject],
        with_color: bool = True,
        copy: bool = True,
    ) -> PanoramaBuffers:
        """Ajoute les objets à un rendu de référence sans re-rendre le terrain."""
        ...


@runtime_checkable
class ImpactEvaluator(Protocol):
    """Calcule les métriques d'impact des objets à partir des buffers de rendu."""

    def evaluate(
        self,
        reference: PanoramaBuffers,
        with_objects: PanoramaBuffers,
        objects: Sequence[SceneObject],
        viewpoint: Viewpoint,
        params: ImpactParams,
        horizon: HorizonProfile | None = None,
    ) -> list[ObjectMetrics]:
        """Métriques de chaque objet pour un point de vue (`horizon` optionnel)."""


@runtime_checkable
class HeatmapComputer(Protocol):
    """Calcule la carte de chaleur d'un objet sur les positions candidates."""

    def compute(
        self,
        scene: TerrainScene,
        template: SceneObject,
        viewpoints: Sequence[Viewpoint],
        references: Sequence[PanoramaBuffers],
        params: ImpactParams,
        step_m: float = 1.0,
        max_slope_pct: float = 15.0,
        progress: ProgressCallback | None = None,
    ) -> HeatmapResult:
        """Carte de chaleur `HeatmapResult` pour `template` sur les points de vue."""
