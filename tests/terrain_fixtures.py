"""Scènes synthétiques pour les tests terrain/export (grille alignée comme l'acquisition)."""

from __future__ import annotations

import numpy as np

from vueterrain.domain import (
    Bbox,
    GeoTransform,
    LocalFrame,
    Provenance,
    Raster,
    TerrainScene,
)

IGN = Provenance(
    source="IGN Géoplateforme WMS-R",
    layer="TEST.LAYER",
    url="https://data.geopf.fr/wms-r",
    resolution=0.5,
    license="Licence Ouverte Etalab 2.0",
    attribution="© IGN",
)


def terrain_fn(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Relief doux (pente + ondulations), altitudes autour de 300 m."""
    return (
        300.0
        + 0.05 * (x - 550000.0)
        + 3.0 * np.sin((x - 550000.0) / 9.0) * np.cos((y - 6237700.0) / 11.0)
    )


def make_scene(
    size: float = 100.0,
    res: float = 0.5,
    *,
    hole: bool = False,
    ortho: bool = True,
    canopy: bool = True,
    ortho_res: float = 0.25,
) -> TerrainScene:
    """Scène L93 dont le MNT/MNS couvre `snap` + res/2 par côté (cf. ADR 0005)."""
    bbox = Bbox(550000.0, 6237700.0, 550000.0 + size, 6237700.0 + size)
    snap = bbox.snap(res)
    n = int(round(snap.width / res)) + 1
    t = GeoTransform(snap.xmin - res / 2, snap.ymax + res / 2, res)
    z = np.zeros((n, n), np.float32)
    dtm = Raster(z, t, provenance=(IGN,))
    X, Y = dtm.cell_centers()
    dtm.data[:] = terrain_fn(X, Y).astype(np.float32)
    dsm_data = dtm.data.copy()
    if canopy:
        rng = np.random.default_rng(3)
        mask = (np.hypot(X - 550070.0, Y - 6237730.0) < 8.0).astype(np.float32)
        dsm_data += mask * (6.0 + 0.4 * rng.standard_normal(dsm_data.shape).astype(np.float32))
    if hole:
        dtm.data[40:60, 80:100] = np.nan
        dsm_data[40:60, 80:100] = np.nan
    dsm = Raster(dsm_data, t, provenance=(IGN,))
    ortho_r = None
    if ortho:
        m = int(round(snap.width / ortho_res))
        ot = GeoTransform(snap.xmin, snap.ymax, ortho_res)
        cols = (np.arange(m) + 0.5) * ortho_res / snap.width  # x relatif dans [0,1]
        rows = (np.arange(m) + 0.5) * ortho_res / snap.height  # 0 = nord
        img = np.zeros((m, m, 3), np.uint8)
        img[..., 0] = np.round(255 * cols)[None, :]
        img[..., 1] = np.round(255 * (1 - rows))[:, None]  # croît vers le sud -> y relatif
        img[..., 2] = 80
        ortho_r = Raster(img, ot, provenance=(IGN,))
    frame = LocalFrame.from_bbox(bbox, origin_z=float(np.floor(np.nanmin(dtm.data))))
    return TerrainScene(bbox, dtm, dsm, frame, ortho=ortho_r)
