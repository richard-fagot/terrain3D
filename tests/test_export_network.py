"""Export complet sur la zone test réelle (réseau ; `uv run pytest -m network`)."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest
import rasterio

from vueterrain.acquisition import acquire
from vueterrain.domain import Bbox, Sector, Viewpoint
from vueterrain.export import export_all
from vueterrain.export.meshfiles import read_glb_local
from vueterrain.objects import make_object
from vueterrain.terrain.query import heights_at

BBOX = Bbox(550000.0, 6237700.0, 550200.0, 6237900.0)
OUT = Path(__file__).resolve().parents[1] / "out" / "zone_test"


@pytest.mark.network
def test_zone_test_full_export() -> None:
    cx, cy = BBOX.center
    res = acquire(BBOX, [(cx, cy)], far_radius_m=0)
    sc = res.scene
    vp = Viewpoint("pv1", cx, cy, sectors=(Sector(150.0, 240.0),), label="centre")
    shed = make_object("abri_jardin", cx + 15.0, cy - 10.0)
    t0 = time.time()
    files = export_all(sc, OUT, [vp], [shed], with_ply=True)
    dt = time.time() - t0
    sizes = {k: p.stat().st_size for k, p in files.items()}
    print(f"\nexport {dt:.1f}s", {k: f"{v / 1e6:.1f} Mo" for k, v in sizes.items()})
    assert {"terrain.glb", "terrain.obj", "mnt.tif", "mns.tif", "ortho.tif",
            "metadata.json", "import_blender.py", "scene_objets.glb"} <= set(files)  # fmt: skip
    # §7.2 : altimétrie exportée = source à ±5 cm (GeoTIFF + GLB), 20 points aléatoires
    rng = np.random.default_rng(20260401)  # graine fixée (ADR 0008)
    X, Y = sc.dsm.cell_centers()
    pick = rng.choice(X.size, 20, replace=False)
    with rasterio.open(files["mns.tif"]) as ds:
        got = np.array(
            [v[0] for v in ds.sample(zip(X.ravel()[pick], Y.ravel()[pick], strict=True))]
        )
    assert np.abs(got - sc.dsm.data.ravel()[pick]).max() < 0.05
    mesh, _ = read_glb_local(files["terrain.glb"])
    fr = sc.frame
    near = np.flatnonzero(np.hypot(X - cx, Y - cy).ravel() < 55.0)
    pick = rng.choice(near, 20, replace=False)
    z = heights_at(
        mesh.vertices,
        mesh.faces,
        np.column_stack([X.ravel()[pick] - fr.origin_x, Y.ravel()[pick] - fr.origin_y]),
    )
    assert np.abs(z + fr.origin_z - sc.dsm.data.ravel()[pick]).max() < 0.05
