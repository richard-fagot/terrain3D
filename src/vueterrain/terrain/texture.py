"""Texture du terrain : ortho rééchantillonnée sur l'emprise exacte du maillage.

UV planaires : (x, y) monde -> (u, v) avec u = (x - xmin)/L, v = (y - ymin)/H sur l'emprise de
la texture (v = 0 au sud ; l'image a le nord en haut, ce qui correspond à la convention glTF/trimesh
après son retournement de v à l'export).

Attention (ADR 0005) : le raster altimétrique déborde d'un demi-pixel par côté de `bbox.snap` alors
que l'ortho est exactement sur `snap`. L'emprise du maillage (centres de pixels) vaut `snap` ;
on découpe donc l'ortho sur cette emprise, par fenêtre flottante (sans décalage de pixel).
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray
from PIL import Image
from PIL.JpegImagePlugin import JpegImageFile

from vueterrain.domain import Bbox, Raster

DEFAULT_MAX_SIZE = 8192
DEFAULT_JPEG_QUALITY = 90


class _RawJpegImage(JpegImageFile):
    """Image JPEG dont `save()` réécrit les octets d'origine (trimesh ré-encoderait en q=75)."""

    raw: bytes = b""

    def save(self, fp, format=None, **params):  # type: ignore[no-untyped-def]  # noqa: A002
        if hasattr(fp, "write"):
            fp.write(self.raw)
        else:
            Path(fp).write_bytes(self.raw)


def _raw_jpeg(data: bytes) -> Image.Image:
    img = _RawJpegImage(io.BytesIO(data))
    img.raw = data
    img.load()
    return img


@dataclass(slots=True)
class TerrainTexture:
    """Texture JPEG de l'ortho sur l'emprise du maillage, avec UV planaires."""

    image: Image.Image  # RGB, format JPEG conservé
    extent: Bbox  # emprise monde couverte (UV = position relative dans cette emprise)
    jpeg: bytes  # image encodée
    warnings: tuple[str, ...] = ()

    @property
    def size(self) -> tuple[int, int]:
        """Dimensions (largeur, hauteur) de la texture, en pixels."""
        return self.image.size

    def uv(self, xy: NDArray[np.float64]) -> NDArray[np.float32]:
        """UV planaires pour des points monde (N, 2)."""
        e = self.extent
        u = np.clip((xy[:, 0] - e.xmin) / e.width, 0.0, 1.0)
        v = np.clip((xy[:, 1] - e.ymin) / e.height, 0.0, 1.0)
        return np.column_stack([u, v]).astype(np.float32)


def build_texture(
    ortho: Raster,
    extent: Bbox,
    max_size: int = DEFAULT_MAX_SIZE,
    quality: int = DEFAULT_JPEG_QUALITY,
    attribution: str = "",
) -> TerrainTexture:
    """Découpe l'ortho sur `extent`, réduite à `max_size` px max (pas de sur-échantillonnage)."""
    if ortho.data.ndim != 3 or ortho.data.shape[2] < 3:
        raise ValueError("l'ortho doit être RGB (rows, cols, 3)")
    t = ortho.transform
    warnings: list[str] = []
    ob = ortho.bbox
    ext = Bbox(
        max(extent.xmin, ob.xmin),
        max(extent.ymin, ob.ymin),
        min(extent.xmax, ob.xmax),
        min(extent.ymax, ob.ymax),
        extent.crs,
    )
    lost = max(
        ob.xmin - extent.xmin,
        extent.xmax - ob.xmax,
        ob.ymin - extent.ymin,
        extent.ymax - ob.ymax,
        0.0,
    )
    if lost > t.res:
        warnings.append(f"ortho plus petite que le maillage de {lost:.2f} m : bord non texturé")
    # fenêtre en coordonnées pixel flottantes (coin nord-ouest du pixel (0,0) = (0,0))
    left = (ext.xmin - t.x0) / t.res
    right = (ext.xmax - t.x0) / t.res
    top = (t.y0 - ext.ymax) / t.res
    bottom = (t.y0 - ext.ymin) / t.res
    src = Image.fromarray(np.ascontiguousarray(ortho.data[..., :3], dtype=np.uint8), "RGB")
    wpx, hpx = right - left, bottom - top
    scale = min(1.0, max_size / max(wpx, hpx))
    out_w = max(1, int(round(wpx * scale)))
    out_h = max(1, int(round(hpx * scale)))
    img = src.resize((out_w, out_h), Image.Resampling.LANCZOS, box=(left, top, right, bottom))
    buf = io.BytesIO()
    save_kw: dict[str, Any] = {"quality": quality, "optimize": True}
    if attribution:  # attributions : commentaire JPEG (COM) + EXIF ImageDescription / Copyright
        exif = Image.Exif()
        exif[0x010E] = attribution
        exif[0x8298] = attribution
        save_kw.update(comment=attribution.encode("utf-8"), exif=exif.tobytes())
    img.save(buf, "JPEG", **save_kw)
    data = buf.getvalue()
    return TerrainTexture(_raw_jpeg(data), ext, data, tuple(warnings))
