"""Raccord LiDAR HD / RGE ALTI : correction du biais et fondu à la frontière des trous.

Le RGE ALTI utilisé en repli diffère du LiDAR HD (biais systématique, parfois > 1 m) : un simple
remplissage crée un mur rectiligne à la limite de couverture. On mesure le biais médian
LiDAR − RGE sur une bande de recouvrement (pixels LiDAR valides à ≤ `BAND_M` de la limite), on
l'ajoute au RGE, puis on propage le résidu local (lissé) dans le trou avec un poids décroissant
sur `FADE_M` mètres (distance à la limite via `distance_transform_edt`). Les pixels LiDAR valides
ne sont jamais modifiés.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy import ndimage

BAND_M = 20.0  # largeur de la bande de recouvrement côté LiDAR
FADE_M = 10.0  # largeur du fondu du résidu côté trou
SMOOTH_M = 2.0  # lissage du résidu (fenêtre carrée)
MIN_BAND_PX = 30  # en dessous, le biais n'est pas estimé (0)


@dataclass(frozen=True, slots=True)
class BlendInfo:
    """Raccord LiDAR HD / RGE ALTI : biais estimé, dispersion et largeur du fondu."""

    applied: bool
    bias_m: float = 0.0  # médiane de (LiDAR − RGE) sur la bande
    std_m: float = 0.0  # écart-type de (LiDAR − RGE) sur la bande
    n_band: int = 0
    fade_m: float = FADE_M

    def note(self) -> str:
        """Ligne de provenance décrivant le raccord (appliqué ou non)."""
        if not self.applied:
            return (
                f"raccord LiDAR/RGE ALTI : recouvrement insuffisant ({self.n_band} px), "
                "biais non corrigé"
            )
        return (
            f"raccord LiDAR/RGE ALTI : biais médian LiDAR−RGE {self.bias_m:+.2f} m "
            f"(écart-type {self.std_m:.2f} m, {self.n_band} px à ≤ {BAND_M:g} m de la limite) "
            f"corrigé ; résidu fondu sur {self.fade_m:g} m"
        )


def needed_mask(holes: NDArray[np.bool_], res: float) -> NDArray[np.bool_]:
    """Pixels où RGE ALTI est nécessaire : les trous + la bande de recouvrement LiDAR."""
    valid = ~holes
    if not valid.any():
        return holes.copy()
    dist = ndimage.distance_transform_edt(valid)
    return holes | (valid & (dist * res <= BAND_M))


def fill_with_blend(
    lidar: NDArray[np.float32], rge: NDArray[np.float32], res: float
) -> tuple[NDArray[np.float32], BlendInfo]:
    """Comble les NaN de `lidar` avec `rge` corrigé du biais et fondu à la frontière."""
    holes = np.isnan(lidar)
    out = lidar.copy()
    usable = holes & np.isfinite(rge)
    valid = ~holes
    if not holes.any() or not valid.any():
        out[usable] = rge[usable]
        return out, BlendInfo(False)
    dist_in = ndimage.distance_transform_edt(valid)
    band = valid & (dist_in * res <= BAND_M) & np.isfinite(rge)
    n = int(band.sum())
    if n < MIN_BAND_PX:
        out[usable] = rge[usable]
        return out, BlendInfo(False, n_band=n)
    diff = (lidar[band] - rge[band]).astype(np.float64)
    bias = float(np.median(diff))
    std = float(diff.std())
    rge_c = rge.astype(np.float64) + bias
    k = max(3, int(round(SMOOTH_M / res)) | 1)
    resid = np.where(band, lidar.astype(np.float64) - rge_c, 0.0)
    w = band.astype(np.float64)
    num = ndimage.uniform_filter(resid, k, mode="constant")
    den = ndimage.uniform_filter(w, k, mode="constant")
    smooth = np.where(den > 1e-9, num / np.maximum(den, 1e-9), 0.0)
    dist_out, idx = ndimage.distance_transform_edt(holes, return_indices=True)
    weight = np.clip(1.0 - dist_out * res / FADE_M, 0.0, 1.0)
    fill = rge_c + weight * smooth[idx[0], idx[1]]
    out[usable] = fill[usable].astype(np.float32)
    return out, BlendInfo(True, bias, std, n)
