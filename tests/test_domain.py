"""Tests des modèles purs du domaine."""

import json
import math

import numpy as np
import pytest

from vueterrain.domain import (
    Bbox,
    GeoTransform,
    LocalFrame,
    ObjectShape,
    PanoramaBuffers,
    PanoramaSpec,
    Raster,
    SceneObject,
    Sector,
    Session,
    Viewpoint,
    angular_distance_to_arc,
)


def test_bbox_basics():
    b = Bbox(0, 0, 200, 100)
    assert b.area == 20000
    assert b.center == (100, 50)
    assert b.buffer(10).width == 220
    assert Bbox(0.3, 0.2, 10.1, 9.9).snap(0.5) == Bbox(0.0, 0.0, 10.5, 10.0)
    with pytest.raises(ValueError):
        Bbox(1, 0, 0, 1)


def test_local_frame_roundtrip():
    f = LocalFrame.from_bbox(Bbox(560000, 6230000, 560200, 6230200), origin_z=300)
    p = f.to_local(560100, 6230150, 310)
    assert np.allclose(p, [0, 50, 10])
    assert np.allclose(f.to_world(p), [560100, 6230150, 310])


def test_raster_geometry_and_sample():
    # Plan incliné z = x + 2y, pas 0.5 m
    t = GeoTransform(x0=0.0, y0=10.0, res=0.5)
    r = Raster(np.zeros((20, 20), np.float32), t)
    X, Y = r.cell_centers()
    r.data[:] = X + 2 * Y
    assert r.bbox == Bbox(0, 0, 10, 10)
    rng = np.random.default_rng(0)
    xs, ys = rng.uniform(0.3, 9.7, 50), rng.uniform(0.3, 9.7, 50)
    assert np.allclose(r.sample(xs, ys), xs + 2 * ys, atol=1e-4)
    assert np.isnan(r.sample(-5, 5)[0])
    w = r.window(Bbox(2, 2, 4, 4))
    assert w.shape == (4, 4)
    assert w.bbox == Bbox(2, 2, 4, 4)


def test_angular_distance_and_sector_weight():
    assert angular_distance_to_arc(200, 150, 240) == 0
    assert angular_distance_to_arc(260, 150, 240) == pytest.approx(20)
    assert angular_distance_to_arc(10, 350, 20) == 0  # arc traversant le nord
    s = Sector(150, 240, falloff_deg=30)
    assert s.weight(200) == pytest.approx(1)
    assert s.weight(255) == pytest.approx(0.5)
    assert s.weight(270) == pytest.approx(0)
    assert s.weight(0) == 0
    vp = Viewpoint("a", 0, 0)
    assert vp.sector_weight(np.array([0.0, 123.0])).tolist() == [1.0, 1.0]
    with pytest.raises(ValueError):
        _ = vp.eye_z
    assert vp.with_ground(100).eye_z == pytest.approx(101.10)


def test_object_corners_rotation():
    o = SceneObject("abri", ObjectShape.BOX, x=10, y=20, width=3, depth=2, height=2.3, base_z=5)
    c = o.bounding_corners()
    assert c.shape == (8, 3)
    assert c[:, 0].min() == pytest.approx(8.5) and c[:, 1].max() == pytest.approx(21)
    o90 = SceneObject(
        "abri", ObjectShape.BOX, x=0, y=0, width=3, depth=2, height=1, rotation_deg=90, base_z=0
    )
    fp = o90.footprint_xy()
    assert fp[:, 0].max() == pytest.approx(1) and fp[:, 1].max() == pytest.approx(1.5)
    with pytest.raises(ValueError):
        SceneObject("p", ObjectShape.CYLINDER, x=0, y=0, height=2)


def test_panorama_spec():
    s = PanoramaSpec()
    assert (s.width, s.height) == (3600, 500)
    assert s.azimuths()[0] == pytest.approx(0.05)
    r, c = s.angle_to_pixel(0.05, 29.95)
    assert (r, c) == pytest.approx((0, 0))
    # Somme des angles solides de la bande = 2π (sin 30° - sin(-20°))
    total = s.pixel_solid_angle().sum() * s.width
    assert total == pytest.approx(
        2 * math.pi * (math.sin(math.radians(30)) + math.sin(math.radians(20)))
    )
    with pytest.raises(ValueError):
        PanoramaBuffers(s, np.zeros((2, 2), np.float32), np.zeros((2, 2), np.int32))


def test_session_json_roundtrip():
    s = Session(
        bbox=Bbox(0, 0, 10, 10),
        viewpoints=[Viewpoint("t", 1, 2, sectors=(Sector(150, 240),))],
        objects=[SceneObject("abri", ObjectShape.BOX, 3, 4, 2.3, width=3, depth=2)],
    )
    s2 = Session.from_dict(json.loads(json.dumps(s.to_dict())))
    assert s2.to_dict() == s.to_dict()


def test_impact_params_validation():
    from vueterrain.domain import ImpactParams

    with pytest.raises(ValueError):
        ImpactParams(horizon_saturation_deg=0)
    with pytest.raises(ValueError):
        ImpactParams(w_landscape=0, w_horizon=0, w_solid_angle=0)
