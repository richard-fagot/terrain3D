"""Photo 360° de contrôle (optionnelle) via l'API STAC Panoramax.

`find_nearest_360` interroge `api.panoramax.xyz` puis `panoramax.ign.fr` (URL lues dans
sources.json), filtre les photos 360° (`field_of_view == 360` ou image 2:1), télécharge
l'asset `sd` dans le cache et retourne la licence lue dans `properties.license`.
Aucune photo : `None` (cas normal, pas une erreur).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vueterrain.acquisition.cache import DiskCache
from vueterrain.acquisition.http import (
    ALLOWED_HOSTS,
    AcquisitionError,
    HttpClient,
    NetworkUnavailableError,
    default_client,
    host_of,
)
from vueterrain.acquisition.sources import Sources, load_sources
from vueterrain.acquisition.wms import check_image

SEARCH_TTL_S = 24 * 3600.0
REFUSED_TTL_S = 30 * 24 * 3600.0
SEARCH_LIMIT = 200
MAX_CANDIDATES = 5


@dataclass(frozen=True, slots=True)
class Panoramax360:
    """Photo 360° Panoramax retenue : position, distance, cap, licence et fichier local."""

    id: str
    api: str
    x: float  # L93
    y: float
    distance_m: float
    datetime: str | None
    license: str
    license_url: str | None
    producer: str | None
    azimuth: float | None
    size: tuple[int, int] | None
    asset_url: str
    path: Path  # fichier image `sd` dans le cache
    attribution: str


def is_360(props: dict[str, Any]) -> bool:
    """Vrai si les propriétés STAC décrivent une image 360° (champ de vue ou ratio 2:1)."""
    io = props.get("pers:interior_orientation") or {}
    if io.get("field_of_view") == 360:
        return True
    dims = io.get("sensor_array_dimensions") or []
    return len(dims) == 2 and dims[1] > 0 and abs(dims[0] / dims[1] - 2.0) < 0.02


def _validate_search(raw: bytes) -> None:
    try:
        if not isinstance(json.loads(raw)["features"], list):
            raise ValueError("features")
    except (ValueError, KeyError, TypeError) as e:
        raise AcquisitionError("réponse STAC illisible") from e


def find_nearest_360(
    x: float,
    y: float,
    radius_m: float,
    *,
    client: HttpClient | None = None,
    cache: DiskCache | None = None,
    sources: Sources | None = None,
    warnings: list[str] | None = None,
    max_candidates: int = MAX_CANDIDATES,
) -> Panoramax360 | None:
    """Photo 360° la plus proche de (x, y) (L93) dans un rayon `radius_m`, ou None.

    Un candidat dont l'asset est hébergé hors liste blanche (y compris par redirection) est
    écarté et le suivant est essayé, dans la limite de `max_candidates` téléchargements par API.
    Le refus est mémorisé en cache par identifiant de photo (pas de nouvelle requête au
    lancement suivant) ; une erreur de transport (réseau absent) arrête tout. Les écarts sont
    résumés en UNE ligne de `warnings`.
    """
    warnings = warnings if warnings is not None else []
    from pyproj import Transformer

    client = client or default_client()
    cache = cache or DiskCache()
    need = (sources or load_sources()).need("panoramax")
    apis = [u for u in (need.url, need.url_alt) if u]

    to_ll = Transformer.from_crs("EPSG:2154", "EPSG:4326", always_xy=True)
    to_l93 = Transformer.from_crs("EPSG:4326", "EPSG:2154", always_xy=True)
    lon_w, lat_s = to_ll.transform(x - radius_m, y - radius_m)
    lon_e, lat_n = to_ll.transform(x + radius_m, y + radius_m)
    bbox = (min(lon_w, lon_e), min(lat_s, lat_n), max(lon_w, lon_e), max(lat_s, lat_n))

    errors: list[str] = []
    answered = False
    skipped = 0

    def summary() -> None:
        if skipped:
            warnings.append(
                f"Panoramax : {skipped} photo(s) 360° écartée(s) (asset hors liste blanche "
                "ou illisible)"
            )

    for api in apis:
        key = DiskCache.make_key("STAC|" + api, "search", bbox, 0.0, "json", str(SEARCH_LIMIT))

        def fetch(api: str = api) -> bytes:
            params = {"bbox": ",".join(f"{v:.6f}" for v in bbox), "limit": SEARCH_LIMIT}
            return client.get(f"{api}/search", params=params).content

        try:
            raw = cache.get_or_fetch(key, fetch, max_age_s=SEARCH_TTL_S, validate=_validate_search)
            feats = json.loads(raw).get("features", [])
        except NetworkUnavailableError as e:
            summary()
            raise NetworkUnavailableError(f"Panoramax indisponible (réseau) : {e}") from e
        except (AcquisitionError, ValueError) as e:
            errors.append(f"{api}: {e}")
            continue
        answered = True
        cands: list[tuple[float, dict[str, Any], float, float]] = []
        for f in feats:
            props = f.get("properties", {})
            sd = (f.get("assets") or {}).get("sd", {}).get("href")
            if not sd or not is_360(props):
                continue
            if host_of(sd) not in ALLOWED_HOSTS:
                skipped += 1
                continue
            lon, lat = f["geometry"]["coordinates"][:2]
            fx, fy = to_l93.transform(lon, lat)
            d = math.hypot(fx - x, fy - y)
            if d <= radius_m:
                cands.append((d, f, fx, fy))
        cands.sort(key=lambda c: c[0])
        chosen: tuple[float, dict[str, Any], float, float, str] | None = None
        tried = 0
        for d, f, fx, fy in cands:
            sd = f["assets"]["sd"]["href"]
            ikey = DiskCache.make_key("panoramax-asset", f["id"], (0, 0, 0, 0), 0.0, "sd")
            rkey = DiskCache.make_key("panoramax-refused", f["id"], (0, 0, 0, 0), 0.0, "sd")
            if tried >= max_candidates:
                break
            if cache.get(rkey, max_age_s=REFUSED_TTL_S) is not None:
                tried += 1  # refus déjà connu : aucune requête, mais compte dans la limite
                skipped += 1
                continue

            def fetch_asset(url: str = sd) -> bytes:
                return client.get(url, ogc_check=False).content

            tried += 1
            try:
                cache.get_or_fetch(ikey, fetch_asset, suffix=".jpg", validate=check_image)
            except NetworkUnavailableError as e:
                summary()
                raise NetworkUnavailableError(f"Panoramax indisponible (réseau) : {e}") from e
            except AcquisitionError as e:  # dont HostNotAllowedError (redirection hors liste)
                skipped += 1
                cache.put(rkey, str(e).encode()[:300])
                continue
            chosen = (d, f, fx, fy, ikey)
            break
        if chosen is None:
            continue
        summary()
        d, f, fx, fy, ikey = chosen
        props = f["properties"]
        sd = f["assets"]["sd"]["href"]
        dims = (props.get("pers:interior_orientation") or {}).get("sensor_array_dimensions")
        lic_link = next(
            (link.get("href") for link in f.get("links", []) if link.get("rel") == "license"), None
        )
        return Panoramax360(
            id=str(f["id"]),
            api=api,
            x=fx,
            y=fy,
            distance_m=d,
            datetime=props.get("datetime"),
            license=str(props.get("license", "")),
            license_url=lic_link,
            producer=props.get("geovisio:producer"),
            azimuth=props.get("view:azimuth"),
            size=(int(dims[0]), int(dims[1])) if dims and len(dims) == 2 else None,
            asset_url=sd,
            path=cache.path_for(ikey, ".jpg"),
            attribution=need.attribution,
        )
    summary()
    if errors and not answered:
        raise AcquisitionError("Panoramax indisponible : " + " ; ".join(errors))
    return None
