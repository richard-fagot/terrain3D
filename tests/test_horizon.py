"""Horizon lointain : tests analytiques (courbure + réfraction) sur terrain synthétique."""

from __future__ import annotations

import math

import numpy as np
import pytest
from PIL import Image

from tests import synthetic
from vueterrain.domain import EARTH_RADIUS_M, REFRACTION_K, Bbox, Viewpoint
from vueterrain.domain.protocols import HorizonComputer
from vueterrain.horizon import (
    RayHorizonComputer,
    curvature_drop,
    horizon_to_png,
    ray_distances,
    read_horizon_csv,
    write_horizon_csv,
)


def test_curvature_drop_formula():
    d = 20_000.0
    expected = d**2 * (1 - REFRACTION_K) / (2 * EARTH_RADIUS_M)
    assert curvature_drop(d) == pytest.approx(expected)
    assert curvature_drop(d) == pytest.approx(27.31, abs=0.01)
    assert curvature_drop(d, k=0.0) > curvature_drop(d)


def test_ray_distances_increasing_and_capped_by_resolution():
    d = ray_distances(res=25.0, max_distance_m=50_000.0, az_step_deg=0.1)
    steps = np.diff(d)
    assert d[0] > 0 and d[-1] == pytest.approx(50_000.0, abs=25.0)
    assert np.all(steps > 0)
    assert np.all(np.diff(steps[:-1]) >= -1e-9)  # pas croissant (dernier pas tronqué)
    assert steps.max() <= 25.0 + 1e-9  # plafonné par la résolution du DEM
    assert steps[0] < 25.0  # fin près du point de vue


def test_implements_protocol():
    assert isinstance(RayHorizonComputer(), HorizonComputer)


@pytest.fixture(scope="module")
def cone_case():
    """Montagne conique : sommet 1500 m à 20 km plein est, P au niveau 0."""
    res = 25.0
    dem, (cx, cy) = synthetic.cone_at_distance(
        distance_m=20_000.0, azimuth_deg=90.0, height=1500.0, base_radius=3000.0, res=res
    )
    vp = Viewpoint("P", 0.0, 0.0, eye_height=1.1)
    prof = RayHorizonComputer().compute(dem, vp, az_step_deg=0.1, max_distance_m=30_000.0)
    return dem, (cx, cy), vp, prof


def test_reference_d_cone_horizon_with_curvature(cone_case):
    """Test de référence (d) : horizon d'une montagne conique à 20 km.

    Valeur analytique : el = atan((H - d²(1-k)/(2R) - h_oeil) / d) au sommet (le cône est
    assez raide pour que le maximum angulaire soit le sommet). Tolérance ±0,05° :
    l'échantillonnage (pas <= 25 m, donc sommet raté d'au plus 12,5 m sur une pente de 0,5)
    donne une erreur <= 6,25 m / 20 km = 0,018° ; 0,05° reste inférieur à l'effet de la
    courbure (27,3 m / 20 km = 0,078°), qu'un calcul sans correction ne passerait donc pas.
    """
    _, (cx, _), _, prof = cone_case
    d = cx
    analytic = math.degrees(math.atan((1500.0 - curvature_drop(d) - 1.1) / d))
    uncorrected = math.degrees(math.atan((1500.0 - 1.1) / d))
    assert prof.azimuths_deg.shape == (3600,)
    i = int(np.argmin(np.abs(prof.azimuths_deg - 90.0)))
    assert prof.azimuths_deg[i] == pytest.approx(90.0)
    assert prof.elevations_deg[i] == pytest.approx(analytic, abs=0.05)
    assert abs(uncorrected - analytic) > 0.05  # la correction est indispensable
    assert prof.distances_m[i] == pytest.approx(20_000.0, abs=50.0)
    assert int(np.argmax(prof.elevations_deg)) == i
    # Interpolation circulaire du domaine
    assert prof.elevation_at(np.array([90.0]))[0] == pytest.approx(prof.elevations_deg[i])


def test_cone_angular_width(cone_case):
    """Demi-largeur angulaire du cône (au niveau de la base) ≈ asin(Rb / d)."""
    _, _, _, prof = cone_case
    above = prof.azimuths_deg[prof.elevations_deg > 0.5]
    half = math.degrees(math.asin(3000.0 / 20_000.0))
    assert above.min() > 90.0 - half and above.max() < 90.0 + half


def test_flat_plane_curvature_horizon():
    """Plan z = 0 : el(d) = -(c·d + e/d), maximum -2·sqrt(c·e) en d = sqrt(e/c)."""
    res = 20.0
    dem = synthetic.flat(Bbox.around(0.0, 0.0, 10_000.0), res, 0.0)
    vp = Viewpoint("P", 0.0, 0.0, eye_height=1.1, ground_z=0.0)
    prof = RayHorizonComputer().compute(dem, vp, az_step_deg=1.0, max_distance_m=9000.0)
    c = (1 - REFRACTION_K) / (2 * EARTH_RADIUS_M)
    expected = -math.degrees(2 * math.sqrt(c * 1.1))
    assert np.allclose(prof.elevations_deg, expected, atol=2e-4)
    assert np.allclose(prof.distances_m, math.sqrt(1.1 / c), rtol=0.05)


def test_azimuth_convention_north_and_ground_from_dem():
    """Un cône au nord sort à l'azimut 0 ; ground_z non renseigné => lu sur le DEM."""
    dem, _ = synthetic.cone_at_distance(2000.0, 0.0, 300.0, 400.0, res=10.0)
    dem.data += np.float32(100.0)
    prof = RayHorizonComputer().compute(dem, Viewpoint("P", 0.0, 0.0), max_distance_m=5000.0)
    k = int(np.argmax(prof.elevations_deg))
    assert prof.azimuths_deg[k] == pytest.approx(0.0)
    expected = math.degrees(math.atan((300.0 - curvature_drop(2000.0) - 1.1) / 2000.0))
    assert prof.elevations_deg[k] == pytest.approx(expected, abs=0.05)


def test_csv_roundtrip_and_png(tmp_path, cone_case):
    _, _, _, prof = cone_case
    csv_path = tmp_path / "horizon_P.csv"
    write_horizon_csv(prof, csv_path)
    header = csv_path.read_text().splitlines()[0]
    assert header == "azimuth_deg,elevation_deg,distance_m"
    back = read_horizon_csv(csv_path, viewpoint_id="P")
    assert np.allclose(back.azimuths_deg, prof.azimuths_deg)
    assert np.allclose(back.elevations_deg, prof.elevations_deg, atol=1e-5)
    assert np.allclose(back.distances_m, prof.distances_m, atol=0.01)
    png = tmp_path / "horizon_P.png"
    horizon_to_png(prof, png, width=1200, height=300)
    with Image.open(png) as im:
        assert im.size == (1200, 300)
        assert im.mode == "RGB"
