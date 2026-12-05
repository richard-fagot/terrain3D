"""Attributions et licences obligatoires (CLAUDE.md) et collecte des provenances de la scène."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from vueterrain.credits import (
    ALL_ATTRIBUTIONS,
    ATTRIBUTION_COPERNICUS,
    ATTRIBUTION_IGN,
    ATTRIBUTION_OSM,
    ATTRIBUTION_PANORAMAX,
)
from vueterrain.domain import Provenance, Raster, TerrainScene

__all__ = [
    "ALL_ATTRIBUTIONS",
    "ATTRIBUTION_COPERNICUS",
    "ATTRIBUTION_IGN",
    "ATTRIBUTION_OSM",
    "ATTRIBUTION_PANORAMAX",
    "LICENSE_URLS",
    "attributions_for",
    "scene_provenance",
]

LICENSE_URLS = {
    ATTRIBUTION_IGN: "https://www.etalab.gouv.fr/licence-ouverte-open-licence/",
    ATTRIBUTION_OSM: "https://www.openstreetmap.org/copyright",
    ATTRIBUTION_PANORAMAX: "https://creativecommons.org/licenses/by-sa/4.0/",
    ATTRIBUTION_COPERNICUS: "https://spacedata.copernicus.eu/documents/20126/0/"
    "CSCDA_ESA_Mission-specific+Annex.pdf",
}


def scene_provenance(
    scene: TerrainScene, extra: Sequence[tuple[str, Raster]] = ()
) -> list[tuple[str, Provenance]]:
    """(rôle, provenance) de chaque couche de la scène (MNT, MNS, ortho, ortho intermédiaire,
    relief lointain) ; `extra` : couches supplémentaires (ex. DEM intermédiaires)."""
    layers: list[tuple[str, Raster | None]] = [
        ("MNT", scene.dtm),
        ("MNS", scene.dsm),
        ("Ortho", scene.ortho),
        ("Ortho intermédiaire", scene.mid_ortho),
        ("Relief lointain", scene.far_dem),
        *extra,
    ]
    return [(role, p) for role, r in layers if r is not None for p in r.provenance]


def attributions_for(provenance: Iterable[Provenance], panoramax: bool = False) -> list[str]:
    """Attributions courtes à afficher sur une image : celles des sources utilisées."""
    provs = list(provenance)
    out: list[str] = []
    text = " ".join(f"{p.source} {p.attribution} {p.license}" for p in provs)
    if not provs or "IGN" in text:
        out.append(ATTRIBUTION_IGN)
    if "Copernicus" in text:
        out.append(ATTRIBUTION_COPERNICUS)
    if "OpenStreetMap" in text or "OSM" in text:
        out.append(ATTRIBUTION_OSM)
    if panoramax:
        out.append(ATTRIBUTION_PANORAMAX)
    return out
