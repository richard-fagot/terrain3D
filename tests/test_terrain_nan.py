"""Maillage avec NaN : aucun NaN recouvert, aucun nœud valide perdu, tous les nœuds contrôlés."""

import numpy as np
import pytest

from tests.terrain_fixtures import make_scene
from vueterrain.domain import Raster
from vueterrain.terrain import build_terrain_mesh, vertical_error

VP = [(550050.0, 6237750.0)]


def _variant(kind: str) -> Raster:
    sc = make_scene(canopy=True)
    d = sc.dsm.data.copy()
    if kind == "scatter":
        d[np.random.default_rng(1).random(d.shape) < 0.01] = np.nan
    elif kind == "hole":
        d[40:60, 80:100] = np.nan
    elif kind == "band":
        i, j = np.indices(d.shape)
        d[np.abs(i - j) < 3] = np.nan
    return Raster(d, sc.dsm.transform)


@pytest.mark.parametrize("kind", ["clean", "scatter", "hole", "band"])
@pytest.mark.parametrize("decimate", [True, False])
def test_every_valid_node_is_checked_and_no_nan_is_covered(kind: str, decimate: bool) -> None:
    sc = make_scene(canopy=True)
    r = _variant(kind)
    m = build_terrain_mesh(r, sc.frame, VP, near_radius=25.0, max_error=0.3, decimate=decimate)
    e = vertical_error(m, r, VP, 25.0)
    assert e["nan_nodes_covered"] == 0
    assert e["uncovered_valid_nodes"] == 0
    assert e["checked_nodes"] == e["valid_nodes"] == float(np.isfinite(r.data).sum())
    assert e["max_error_near_m"] < 1e-3
    if decimate:
        assert e["max_error_m"] <= 0.3 + 1e-3
        full = build_terrain_mesh(r, sc.frame, decimate=False)
        assert m.n_faces < 0.5 * full.n_faces
    else:
        assert e["max_error_m"] < 1e-3
