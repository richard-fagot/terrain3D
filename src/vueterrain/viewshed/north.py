"""Nord du quadrillage Lambert-93 et nord géographique (vrai).

Tous les azimuts internes (panoramas, horizons, secteurs) sont comptés depuis le **nord du
quadrillage L93** (axe +Y), convention de l'ADR 0001. Le nord vrai (méridien) en diffère de
la convergence des méridiens γ : ≈ −1,34° au point test (1,16° E), ≈ +5° en Alsace, ≈ −5°
à la pointe bretonne (γ = n·(λ − 3°), n ≈ 0,7256 pour le cône Lambert-93).

Convention de signe : ``azimut_vrai = azimut_quadrillage + γ`` ; γ < 0 à l'ouest du méridien
central 3° E. γ est obtenu numériquement (pyproj, différence finie le long du méridien),
sans dépendre de la convention de signe d'une bibliothèque.
"""

from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
from numpy.typing import ArrayLike, NDArray

from vueterrain.domain import DEFAULT_CRS


@lru_cache(maxsize=8)
def _transformers(crs: str):  # type: ignore[no-untyped-def]
    from pyproj import Transformer

    return (
        Transformer.from_crs(crs, "EPSG:4326", always_xy=True),
        Transformer.from_crs("EPSG:4326", crs, always_xy=True),
    )


def meridian_convergence_deg(x: float, y: float, crs: str = DEFAULT_CRS) -> float:
    """γ (°) au point (x, y) : azimut_vrai = azimut_quadrillage + γ."""
    to_ll, to_xy = _transformers(crs)
    lon, lat = to_ll.transform(x, y)
    x1, y1 = to_xy.transform(lon, lat + 1e-3)  # ≈ 111 m vers le nord vrai
    grid_az_of_true_north = math.degrees(math.atan2(x1 - x, y1 - y))
    return -grid_az_of_true_north


def grid_to_true_azimuth(
    az_grid: ArrayLike, x: float, y: float, crs: str = DEFAULT_CRS
) -> NDArray[np.float64]:
    """Azimut quadrillage L93 -> azimut vrai (géographique), au point (x, y)."""
    g = meridian_convergence_deg(x, y, crs)
    return np.mod(np.asarray(az_grid, dtype=np.float64) + g, 360.0)


def true_to_grid_azimuth(
    az_true: ArrayLike, x: float, y: float, crs: str = DEFAULT_CRS
) -> NDArray[np.float64]:
    """Azimut vrai (géographique, ex. cap d'une photo, boussole) -> quadrillage L93."""
    g = meridian_convergence_deg(x, y, crs)
    return np.mod(np.asarray(az_true, dtype=np.float64) - g, 360.0)
