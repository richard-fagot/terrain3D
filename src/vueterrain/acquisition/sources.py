"""Chargement typé de `data/sources.json` (produit par la découverte `scripts/scout_sources.py`).

Aucun nom de couche, URL de service ni valeur nodata n'est codé en dur ailleurs dans
`acquisition/` : tout passe par les objets de ce module.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SOURCES_ENV = "VUETERRAIN_SOURCES"


def project_root() -> Path:
    """Racine du dépôt (là où vivent `data/` et `docs/`)."""
    return Path(__file__).resolve().parents[3]


def default_sources_path() -> Path:
    """Chemin de `data/sources.json` (variable d'environnement prioritaire)."""
    env = os.environ.get(SOURCES_ENV)
    return Path(env) if env else project_root() / "data" / "sources.json"


@dataclass(frozen=True, slots=True)
class NodataRule:
    """Règle nodata lisible par code (`needs.*.nodata_rule`)."""

    value: float
    mask_below: float = -1000.0
    valid_min_m: float = -10.0
    dilate_px: int = 1
    coarse_valid_min_m: float | None = None
    sea_values: tuple[float, ...] = ()

    @staticmethod
    def from_dict(d: dict[str, Any]) -> NodataRule:
        """Règle de nodata lue dans `sources.json`, avec valeurs par défaut."""
        return NodataRule(
            value=float(d["value"]),
            mask_below=float(d.get("mask_below", -1000.0)),
            valid_min_m=float(d.get("valid_min_m", -10.0)),
            dilate_px=int(d.get("dilate_px", 1)),
            coarse_valid_min_m=(
                float(d["coarse_valid_min_m"]) if d.get("coarse_valid_min_m") is not None else None
            ),
            sea_values=tuple(float(v) for v in d.get("sea_values", ())),
        )


@dataclass(frozen=True, slots=True)
class Need:
    """Un besoin de données (`needs.<nom>`) : service, couche, format, règles."""

    name: str
    service: str
    url: str
    layer: str | None
    format: str | None
    crs: str | None
    crs_override: str | None
    max_side_px: int | None
    recommended_max_side_px: int | None
    native_resolution_m: tuple[float, ...]
    requested_resolution_m: float | None
    nodata: float | None
    nodata_rule: NodataRule | None
    byte_order: str | None
    license: str
    license_url: str
    attribution: str
    url_alt: str | None = None
    tile_naming: dict[str, str] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def native_res(self) -> float:
        """Résolution native (la plus fine si plusieurs)."""
        if not self.native_resolution_m:
            raise ValueError(f"{self.name}: pas de résolution native dans sources.json")
        return min(self.native_resolution_m)

    @property
    def tile_px(self) -> int:
        """Côté maximal d'une requête : recommandé (≤ 2048), borné par la limite du serveur."""
        side = self.recommended_max_side_px or self.max_side_px or 2048
        if self.max_side_px:
            side = min(side, self.max_side_px)
        return min(side, 2048)

    @property
    def byte_order_code(self) -> str:
        """Code d'ordre des octets numpy du BIL : `<` (little-endian) ou `>`."""
        return ">" if self.byte_order == "big" else "<"

    @staticmethod
    def from_dict(name: str, d: dict[str, Any]) -> Need:
        """Besoin (couche) construit depuis une entrée `needs` de `sources.json`."""
        native = d.get("native_resolution_m")
        if native is None:
            natives: tuple[float, ...] = ()
        elif isinstance(native, list | tuple):
            natives = tuple(float(v) for v in native)
        else:
            natives = (float(native),)
        rule = d.get("nodata_rule")
        req = d.get("requested_resolution_m")
        nodata = d.get("nodata")
        return Need(
            name=name,
            service=str(d.get("service", "")),
            url=str(d.get("url", "")),
            layer=d.get("layer"),
            format=d.get("format"),
            crs=d.get("crs"),
            crs_override=d.get("crs_override"),
            max_side_px=int(d["max_side_px"]) if d.get("max_side_px") else None,
            recommended_max_side_px=(
                int(d["recommended_max_side_px"]) if d.get("recommended_max_side_px") else None
            ),
            native_resolution_m=natives,
            requested_resolution_m=float(req) if req is not None else None,
            nodata=float(nodata) if nodata is not None else None,
            nodata_rule=NodataRule.from_dict(rule) if rule else None,
            byte_order=d.get("byte_order"),
            license=str(d.get("license", "")),
            license_url=str(d.get("license_url", "")),
            attribution=str(d.get("attribution", "")),
            url_alt=d.get("url_alt"),
            tile_naming=dict(d.get("tile_naming", {})),
            raw=d,
        )


@dataclass(frozen=True, slots=True)
class WfsService:
    """Service WFS auxiliaire (index LiDAR HD, qualité RGE ALTI)."""

    name: str
    url: str
    typename: str
    version: str = "2.0.0"


@dataclass(frozen=True, slots=True)
class Sources:
    """Besoins (couches) et services WFS lus depuis `data/sources.json`."""

    needs: dict[str, Need]
    wfs: dict[str, WfsService]
    user_agent_discovery: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def need(self, name: str) -> Need:
        """Besoin `name` ; KeyError explicite s'il est absent."""
        try:
            return self.needs[name]
        except KeyError:
            raise KeyError(f"besoin « {name} » absent de sources.json") from None

    def wfs_service(self, name: str) -> WfsService:
        """Service WFS `name` ; KeyError explicite s'il est absent."""
        try:
            return self.wfs[name]
        except KeyError:
            raise KeyError(f"service WFS « {name} » absent de sources.json") from None

    @property
    def test_zone_bbox(self) -> tuple[float, float, float, float]:
        """Bbox L93 (xmin, ymin, xmax, ymax) de la zone test."""
        b = self.raw["test_zone"]["bbox_l93"]
        return (float(b[0]), float(b[1]), float(b[2]), float(b[3]))

    @property
    def fallback_zone_bbox(self) -> tuple[float, float, float, float]:
        """Bbox L93 de la zone de secours (sans LiDAR HD)."""
        b = self.raw["fallback_zone"]["bbox_l93"]
        return (float(b[0]), float(b[1]), float(b[2]), float(b[3]))

    @staticmethod
    def from_dict(d: dict[str, Any]) -> Sources:
        """Construit `Sources` depuis le dictionnaire JSON."""
        needs = {k: Need.from_dict(k, v) for k, v in d.get("needs", {}).items()}
        wfs = {
            k: WfsService(
                name=k,
                url=str(v["url"]),
                typename=str(v["typename"]),
                version=str(v.get("version", "2.0.0")),
            )
            for k, v in d.get("wfs_services", {}).items()
        }
        return Sources(needs, wfs, str(d.get("user_agent", "")), d)


_CACHE: dict[Path, Sources] = {}


def load_sources(path: str | Path | None = None) -> Sources:
    """Charge (et mémorise) `sources.json`."""
    p = Path(path) if path else default_sources_path()
    if p not in _CACHE:
        _CACHE[p] = Sources.from_dict(json.loads(p.read_text(encoding="utf-8")))
    return _CACHE[p]
