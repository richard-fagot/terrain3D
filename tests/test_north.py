"""Nord du quadrillage Lambert-93 et nord vrai (convergence des méridiens)."""

from __future__ import annotations

import pytest

from vueterrain.viewshed import (
    grid_to_true_azimuth,
    meridian_convergence_deg,
    true_to_grid_azimuth,
)

PT = (550_100.0, 6_237_800.0)  # point test, 1,156° E


def test_convergence_matches_lambert_formula():
    # γ = n·(λ − 3°), n = 0,7256077650 (cône Lambert-93), λ = 1,1562° E
    assert meridian_convergence_deg(*PT) == pytest.approx(0.7256077650 * (1.156199 - 3.0), abs=0.01)
    assert meridian_convergence_deg(700_000.0, 6_600_000.0) == pytest.approx(0.0, abs=0.02)
    assert meridian_convergence_deg(1_050_000.0, 6_840_000.0) > 3.0  # Alsace


def test_grid_true_roundtrip_and_sign():
    g = meridian_convergence_deg(*PT)
    assert float(grid_to_true_azimuth(0.0, *PT)) == pytest.approx(g % 360.0)
    # le nord vrai est à l'azimut quadrillage −γ ≈ +1,34° à l'ouest du méridien 3° E
    assert float(true_to_grid_azimuth(0.0, *PT)) == pytest.approx(1.338, abs=0.01)
    for az in (0.0, 90.0, 359.5):
        back = true_to_grid_azimuth(grid_to_true_azimuth(az, *PT), *PT)
        assert float(back) == pytest.approx(az, abs=1e-9)
