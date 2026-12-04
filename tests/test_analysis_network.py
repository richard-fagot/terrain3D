"""Analyse réelle de la zone test (réseau) : produit tout dans `out/zone_test_analyse/`.

Lancer : `uv run pytest -m network tests/test_analysis_network.py -s`
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path

import numpy as np
import pytest

from vueterrain.domain import Bbox, ObjectShape, SceneObject, SurfaceClass, Viewpoint

pytestmark = pytest.mark.network

BBOX = Bbox(550_000, 6_237_700, 550_200, 6_237_900)
PV_XY = (550_100.0, 6_237_800.0)
OUT = Path(__file__).resolve().parents[1] / "out" / "zone_test_analyse"
FAR_RADIUS_M = 100_000.0  # ADR 0006
FAR_RES_M = 50.0
MID_RADIUS_M = 5_000.0
MID_RES_M = 5.0


@pytest.fixture(scope="module")
def run():
    from vueterrain.acquisition import (
        DiskCache,
        GeoplateformeElevationProvider,
        default_client,
        find_nearest_360,
        load_sources,
    )
    from vueterrain.acquisition import acquire as acquire_fn
    from vueterrain.analysis import make_sector, run_analysis

    t = {}
    t0 = time.perf_counter()
    acq = acquire_fn(BBOX, [PV_XY], far_radius_m=FAR_RADIUS_M, far_resolution=FAR_RES_M)
    t["acquisition"] = time.perf_counter() - t0
    t0 = time.perf_counter()
    far_dems = None  # cascade par défaut : (*scene.mid_dems, scene.far_dem)
    if not acq.scene.mid_dems:  # repli tant que acquire() ne remplit pas mid_dems
        elev = GeoplateformeElevationProvider(load_sources(), default_client(), DiskCache())
        mid = elev.get_far_dem(Bbox.around(*PV_XY, MID_RADIUS_M), MID_RES_M)
        far_dems = [mid, acq.scene.far_dem]
    t["relief_intermediaire"] = time.perf_counter() - t0
    t0 = time.perf_counter()
    near = find_nearest_360(*PV_XY, 5_000.0)  # attendu : None sur la zone test
    nearest = near or find_nearest_360(*PV_XY, 10_000.0)
    t["panoramax_recherche"] = time.perf_counter() - t0

    vp = Viewpoint(
        "terrasse",
        *PV_XY,
        eye_height=1.10,
        sectors=(make_sector(150, 240),),
        label="terrasse (œil 1,10 m)",
    )
    a = math.radians(195.0)
    abri = SceneObject(
        "abri",
        ObjectShape.BOX,
        PV_XY[0] + 30 * math.sin(a),
        PV_XY[1] + 30 * math.cos(a),
        height=2.3,
        width=3.0,
        depth=2.0,
        rotation_deg=195.0,
        color="#B5651D",
        name="Abri",
    )
    assert acq.scene.far_dem is not None
    t0 = time.perf_counter()
    res = run_analysis(
        acq.scene,
        [vp],
        [abri],
        OUT,
        heatmap_for="abri",
        panoramax={vp.id: nearest},
        far_dems=far_dems,
        progress=lambda s, f: print(f"  [{f:4.0%}] {s}", flush=True),
    )
    t["analyse"] = time.perf_counter() - t0
    t.update({f"analyse.{k}": v for k, v in res.timings.items()})
    hm = res.heatmap
    summary = {
        "timings_s": {k: round(v, 2) for k, v in t.items()},
        "panoramax_within_5km": None if near is None else near.id,
        "panoramax_used": None
        if nearest is None
        else {
            "id": nearest.id,
            "distance_m": round(nearest.distance_m, 1),
            "azimuth": nearest.azimuth,
            "x": nearest.x,
            "y": nearest.y,
        },
        "metrics": [
            {
                "object": m.object_id,
                "viewpoint": m.viewpoint_id,
                "score": round(m.score, 2),
                "solid_angle_sr": m.solid_angle_sr,
                "az_extent": m.az_extent_deg,
                "el_extent": m.el_extent_deg,
            }
            for m in res.metrics
        ],
        "heatmap_initial_score": res.heatmap_initial_score,
        "heatmap_best": []
        if hm is None
        else [
            {
                "x": b.x,
                "y": b.y,
                "estimated": round(b.score, 2),
                "validated": None if b.validated_score is None else round(b.validated_score, 2),
                "in_sector": b.in_sector,
                "margin_deg": b.occlusion_margin_deg,
            }
            for b in hm.best
        ],
        "excluded": {} if hm is None else hm.excluded_reasons,
        "mid_dems_from_acquire": bool(acq.scene.mid_dems),
        "rings": [[r.role, r.resolution_m, r.surface] for r in res.rings],
        "convergence_deg": res.convergence_deg,
        "panoramax_verdict": [c.verdict for c in res.panoramax],
        "heatmap_zero_in_sector": res.heatmap_zero_in_sector,
        "heatmap_in_sector_count": res.heatmap_in_sector_count,
        "heatmap_best_details": res.heatmap_best_details,
        "warnings": res.warnings,
        "notes": res.notes,
    }
    (OUT / "resume.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False))
    print(json.dumps(summary, indent=1, ensure_ascii=False))
    return acq, res, near, nearest


def test_horizon_shows_pyrenees(run):
    _, res, _, _ = run
    hz = res.per_viewpoint["terrasse"].horizon
    assert (OUT / "horizon_terrasse.csv").is_file() and (OUT / "horizon_terrasse.png").is_file()
    sel = (hz.azimuths_deg >= 150) & (hz.azimuths_deg <= 240) & (hz.distances_m > 30_000)
    assert sel.sum() > 300  # crêtes lointaines sur l'essentiel du secteur
    el = hz.elevations_deg[sel]
    assert 1.5 < el.max() < 4.0
    # Mont Valier (2838 m) : ≈ 188° à ≈ 48 km, élévation analytique ≈ 2,85°
    k = (hz.azimuths_deg > 186) & (hz.azimuths_deg < 191)
    i = int(np.argmax(np.where(k, hz.elevations_deg, -90)))
    assert hz.distances_m[i] == pytest.approx(48_000, abs=4_000)
    assert hz.elevations_deg[i] == pytest.approx(2.85, abs=0.25)
    # Au nord (plaine toulousaine) : pas de relief lointain notable (la pente locale du
    # terrain, à moins de 100 m, peut dépasser 0,5°)
    north = ((hz.azimuths_deg < 30) | (hz.azimuths_deg > 345)) & (hz.distances_m > 10_000)
    assert hz.elevations_deg[north].max(initial=-90.0) < 0.5


def test_panorama_shows_far_relief(run):
    _, res, _, _ = run
    ref = res.per_viewpoint["terrasse"].reference
    cols = (ref.spec.azimuths() >= 150) & (ref.spec.azimuths() <= 240)
    far = ref.ids[:, cols] == SurfaceClass.FAR_HORIZON
    assert far.any(axis=0).mean() > 0.3  # relief lointain visible sur ≥ 30 % du secteur
    assert np.nanmax(np.where(far, ref.depth[:, cols], np.nan)) > 50_000
    for n in (
        "panorama_avant.png",
        "panorama_apres.png",
        "panorama_diff.png",
        "panorama_secteur.png",
        "panorama_buffers.npz",
    ):
        assert (OUT / n).is_file()


def test_shelter_metrics_and_heatmap(run):
    _, res, _, _ = run
    m = res.metrics_for("abri")[0]
    assert m.visible and m.score > 0
    hm = res.heatmap
    assert hm is not None and len(hm.best) in (5, 6)
    assert any(b.in_sector for b in hm.best)  # meilleure position DANS le secteur fournie
    assert (OUT / "heatmap_abri.tif").is_file() and (OUT / "heatmap_abri.png").is_file()
    assert hm.best[0].validated_score is not None
    assert hm.best[0].validated_score < res.heatmap_initial_score  # critère §7.4


def test_panoramax_and_report(run):
    _, res, near, nearest = run
    assert near is None or near.distance_m <= 5_000
    if nearest is not None:
        assert (OUT / "panoramax_controle.jpg").is_file()
        chk = res.panoramax[0]
        assert chk.convergence_deg == pytest.approx(-1.34, abs=0.05)
        if nearest.distance_m > 1_000:
            assert not chk.conclusive and "non concluant" in chk.verdict
    text = (OUT / "rapport.html").read_text(encoding="utf-8")
    for s in ("Etalab 2.0", "OpenStreetMap", "CC-BY-SA", "Copernicus"):
        assert s in text
