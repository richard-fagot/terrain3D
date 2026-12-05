"""Scène terrain : rasters fusionnés + repère local + éléments placés."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from vueterrain.domain.geometry import Bbox, LocalFrame
from vueterrain.domain.objects import ObjectShape, SceneObject
from vueterrain.domain.raster import Raster
from vueterrain.domain.viewpoint import Sector, Viewpoint

ABOVE_GROUND_THRESHOLD_M = 0.5  # MNH > seuil => sursol


@dataclass(slots=True)
class TerrainScene:
    """Données nécessaires au rendu et au maillage.

    * dtm / dsm : même grille (même transform et même forme), zone proche. Grille native IGN
      contenant `bbox.snap(res)` (débord possible de res/2 par côté, ADR 0005). Les trous
      résiduels sont comblés par `acquire()` sauf au-delà de 50 % de nodata (NaN + warning).
    * far_dem : DEM grossier étendu (horizon) ; None si non demandé ou indisponible ; peut
      contenir des NaN (mer sans dalle Copernicus).
    * ortho : RGB uint8, résolution propre, emprise exacte `bbox.snap(res_ortho)` (donc
      légèrement plus petite que dtm/dsm).
    * mid_dems : DEM intermédiaires (anneau 0,1–quelques km), du plus fin au plus grossier.
    * mid_ortho : orthophoto RGB uint8 basse résolution couvrant l'anneau intermédiaire (habillage
      du relief au-delà de la zone dans les vues ; ADR 0012) ; None si non demandée.
    * warnings : avertissements d'acquisition dédoublonnés (replis, raccords, sursol absent).
    """

    bbox: Bbox
    dtm: Raster
    dsm: Raster
    frame: LocalFrame
    far_dem: Raster | None = None
    ortho: Raster | None = None
    # DEM intermédiaires entre la scène proche et `far_dem`, du plus fin au plus grossier
    # (ex. MNS LiDAR 5 m sur 2 km). Cascade de rendu = (*mid_dems, far_dem). ADR 0006.
    mid_dems: tuple[Raster, ...] = ()
    mid_ortho: Raster | None = None  # ortho basse résolution de l'anneau intermédiaire (ADR 0012)
    warnings: tuple[str, ...] = ()  # avertissements d'acquisition (replis, trous, sursol absent)

    def __post_init__(self) -> None:
        """Vérifie que le MNT et le MNS partagent la même grille."""
        if self.dtm.shape != self.dsm.shape or self.dtm.transform != self.dsm.transform:
            raise ValueError("dtm et dsm doivent partager la même grille")

    def canopy_height(self) -> Raster:
        """MNH = MNS - MNT (>= 0)."""
        chm = np.maximum(self.dsm.data.astype(np.float32) - self.dtm.data.astype(np.float32), 0)
        return Raster(chm, self.dtm.transform, self.dtm.crs)

    def ground_z(self, x: float, y: float) -> float:
        """Altitude du MNT en (x, y) ; ValueError si le point est en nodata."""
        z = float(self.dtm.sample(x, y)[0])
        if np.isnan(z):
            raise ValueError(f"Pas d'altitude MNT en ({x:.2f}, {y:.2f})")
        return z


@dataclass(slots=True)
class Session:
    """État sauvegardable de l'UI / de la CLI (JSON)."""

    bbox: Bbox | None = None
    viewpoints: list[Viewpoint] = field(default_factory=list)
    objects: list[SceneObject] = field(default_factory=list)
    output_dir: str = "out"

    def to_dict(self) -> dict[str, Any]:
        """Sérialise la session (version 1) en dictionnaire JSON."""
        return {
            "version": 1,
            "bbox": self.bbox.to_dict() if self.bbox else None,
            "viewpoints": [
                {
                    "id": v.id,
                    "x": v.x,
                    "y": v.y,
                    "eye_height": v.eye_height,
                    "weight": v.weight,
                    "label": v.label,
                    "sectors": [
                        {
                            "az_start": s.az_start,
                            "az_end": s.az_end,
                            "falloff_deg": s.falloff_deg,
                            "label": s.label,
                        }
                        for s in v.sectors
                    ],
                }
                for v in self.viewpoints
            ],
            "objects": [
                {
                    "id": o.id,
                    "shape": o.shape.value,
                    "x": o.x,
                    "y": o.y,
                    "height": o.height,
                    "width": o.width,
                    "depth": o.depth,
                    "radius": o.radius,
                    "rotation_deg": o.rotation_deg,
                    "color": o.color,
                    "mesh_path": o.mesh_path,
                    "name": o.name,
                }
                for o in self.objects
            ],
            "output_dir": self.output_dir,
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> Session:
        """Reconstruit une session depuis `to_dict`."""
        return Session(
            bbox=Bbox.from_dict(d["bbox"]) if d.get("bbox") else None,
            viewpoints=[
                Viewpoint(
                    id=v["id"],
                    x=float(v["x"]),
                    y=float(v["y"]),
                    eye_height=float(v.get("eye_height", 1.10)),
                    weight=float(v.get("weight", 1.0)),
                    label=v.get("label", ""),
                    sectors=tuple(Sector(**s) for s in v.get("sectors", [])),
                )
                for v in d.get("viewpoints", [])
            ],
            objects=[
                SceneObject(
                    id=o["id"],
                    shape=ObjectShape(o["shape"]),
                    x=float(o["x"]),
                    y=float(o["y"]),
                    height=float(o["height"]),
                    width=float(o.get("width", 0.0)),
                    depth=float(o.get("depth", 0.0)),
                    radius=float(o.get("radius", 0.0)),
                    rotation_deg=float(o.get("rotation_deg", 0.0)),
                    color=o.get("color", "#8B5A2B"),
                    mesh_path=o.get("mesh_path"),
                    name=o.get("name", ""),
                )
                for o in d.get("objects", [])
            ],
            output_dir=d.get("output_dir", "out"),
        )
