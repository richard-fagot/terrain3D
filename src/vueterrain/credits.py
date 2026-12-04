"""Mentions d'attribution obligatoires (CLAUDE.md) : constante unique, sans dépendance."""

from __future__ import annotations

ATTRIBUTION_IGN = "© IGN – Licence Ouverte Etalab 2.0"
ATTRIBUTION_OSM = "© contributeurs OpenStreetMap"
ATTRIBUTION_PANORAMAX = "Panoramax – CC-BY-SA 4.0"
ATTRIBUTION_COPERNICUS = "Copernicus DEM © DLR/Airbus"

ALL_ATTRIBUTIONS: tuple[str, ...] = (
    ATTRIBUTION_IGN,
    ATTRIBUTION_OSM,
    ATTRIBUTION_PANORAMAX,
    ATTRIBUTION_COPERNICUS,
)
