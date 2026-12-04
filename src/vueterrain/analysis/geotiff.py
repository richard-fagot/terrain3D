"""Écriture GeoTIFF float32 (rasterio) des cartes de chaleur."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import Affine

from vueterrain.domain import Raster


def write_float_geotiff(
    raster: Raster,
    path: str | Path,
    tags: Mapping[str, str] | None = None,
    description: str = "",
) -> Path:
    """GeoTIFF 1 bande float32, NaN = nodata, CRS du raster (EPSG:2154), compression deflate."""
    p = Path(path)
    data = np.asarray(raster.data, dtype=np.float32)
    rows, cols = data.shape
    with rasterio.open(
        p,
        "w",
        driver="GTiff",
        height=rows,
        width=cols,
        count=1,
        dtype="float32",
        crs=raster.crs,
        transform=Affine(*raster.transform.to_affine_tuple()),
        nodata=np.nan,
        compress="deflate",
    ) as ds:
        ds.write(data, 1)
        if tags:
            ds.update_tags(**{k: str(v) for k, v in tags.items()})
        if description:
            ds.set_band_description(1, description)
    return p
