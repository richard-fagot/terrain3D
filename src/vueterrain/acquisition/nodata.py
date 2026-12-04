"""Règles nodata (ADR 0002) : le serveur WMS interpole à travers le nodata hors grille native.

* LiDAR HD sur sa grille native : égalité exacte à la valeur nodata. Aucun seuil de type
  -10 m (des fonds de carrière réels peuvent être sous -10 m). `mask_below` (-1000 m) ne sert
  que de garde-fou : aucune altitude réelle n'est aussi basse.
* RGE ALTI et requêtes grossières : seuil (`mask_below`, `valid_min_m`) puis dilatation de
  `ceil(résolution source / résolution demandée)` pixels, car la contamination est déjà dans
  la source (blocs de 3 à 5 px, golfe du Morbihan).
"""

from __future__ import annotations

import math

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage

from vueterrain.acquisition.sources import NodataRule

# Dilatation prudente (px) quand la résolution source locale est inconnue (WFS qualité KO).
CAUTIOUS_DILATE_PX = 5


def mask_native(a: NDArray[np.floating], rule: NodataRule) -> NDArray[np.float32]:
    """Grille native : masque la valeur nodata exacte (et les non-finis), rien d'autre."""
    out = np.array(a, dtype=np.float32, copy=True)
    bad = ~np.isfinite(out) | (out == np.float32(rule.value)) | (out < np.float32(rule.mask_below))
    out[bad] = np.nan
    return out


def dilation_px(source_res: float | None, requested_res: float, minimum: int = 1) -> int:
    """`ceil(résolution source / résolution demandée)`, au moins `minimum` ; 5 px si inconnue."""
    if source_res is None or source_res <= 0:
        return max(CAUTIOUS_DILATE_PX, minimum)
    return max(int(math.ceil(source_res / requested_res - 1e-9)), minimum)


def mask_coarse(
    a: NDArray[np.floating], rule: NodataRule, dilate_px: int | None = None
) -> NDArray[np.float32]:
    """Requête non native / RGE ALTI : seuils puis dilatation carrée de `dilate_px` pixels."""
    out = np.array(a, dtype=np.float32, copy=True)
    bad = (
        ~np.isfinite(out)
        | (out == np.float32(rule.value))
        | (out < np.float32(rule.mask_below))
        | (out < np.float32(rule.valid_min_m))
    )
    n = rule.dilate_px if dilate_px is None else dilate_px
    if n > 0 and bad.any():
        bad = ndimage.binary_dilation(bad, structure=np.ones((3, 3), bool), iterations=n)
    out[bad] = np.nan
    return out
