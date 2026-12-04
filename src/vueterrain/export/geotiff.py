"""Export GeoTIFF géoréférencés EPSG:2154 (rasterio)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.transform import Affine

from vueterrain.domain import Provenance, Raster

VERTICAL_DATUM = "NGF-IGN69 (altitudes en m)"


def provenance_tags(prov: tuple[Provenance, ...]) -> dict[str, str]:
    tags: dict[str, str] = {}
    if prov:
        tags["SOURCE"] = " | ".join(dict.fromkeys(p.source for p in prov))
        tags["LAYER"] = " | ".join(dict.fromkeys(p.layer for p in prov))
        tags["ATTRIBUTION"] = " | ".join(dict.fromkeys(p.attribution for p in prov))
        tags["LICENSE"] = " | ".join(dict.fromkeys(p.license for p in prov))
        tags["RESOLUTION_M"] = ", ".join(f"{p.resolution:g}" for p in prov)
        tags["FALLBACK_USED"] = str(any(p.fallback_used for p in prov)).lower()
        tags["NODATA_FRACTION"] = f"{max(p.nodata_fraction for p in prov):.6f}"
        notes = [n for p in prov for n in p.notes]
        if notes:
            tags["NOTES"] = " | ".join(notes)
    return tags


def write_geotiff(
    raster: Raster, path: Path, description: str, extra_tags: dict[str, str] | None = None
) -> Path:
    """Écrit un raster 2D float32 (nodata NaN) ou RGB uint8 (rows, cols, 3), compressé Deflate."""
    path = Path(path)
    data = raster.data
    t = raster.transform
    transform = Affine(*t.to_affine_tuple())
    tags = {
        "DESCRIPTION": description,
        "VERTICAL_DATUM": VERTICAL_DATUM,
        **provenance_tags(raster.provenance),
    }
    tags.update(extra_tags or {})
    common = {
        "driver": "GTiff",
        "height": data.shape[0],
        "width": data.shape[1],
        "crs": CRS.from_epsg(2154)
        if raster.crs.upper() == "EPSG:2154"
        else CRS.from_string(raster.crs),
        "transform": transform,
        "compress": "deflate",
        "tiled": False,
    }
    if data.ndim == 2:
        with rasterio.open(
            path, "w", count=1, dtype="float32", nodata=float("nan"), predictor=3, **common
        ) as dst:
            dst.write(data.astype(np.float32), 1)
            dst.update_tags(**tags)
            dst.set_band_description(1, description)
    else:
        rgb = np.ascontiguousarray(data[..., :3], dtype=np.uint8)
        with rasterio.open(
            path, "w", count=3, dtype="uint8", photometric="RGB", predictor=2, **common
        ) as dst:
            dst.write(np.moveaxis(rgb, 2, 0))
            dst.update_tags(**tags)
    return path
