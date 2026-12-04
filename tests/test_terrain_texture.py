import numpy as np

from tests.terrain_fixtures import make_scene
from vueterrain.domain import Bbox
from vueterrain.terrain import build_texture


def test_texture_is_aligned_with_world_coordinates() -> None:
    """L'ortho de test code x relatif dans R et y relatif dans G : on les relit via les UV."""
    sc = make_scene(ortho_res=0.25)
    assert sc.ortho is not None
    snap = sc.bbox.snap(0.5)
    tex = build_texture(sc.ortho, snap, max_size=400)
    assert tex.extent == snap and tex.size == (400, 400)
    img = np.asarray(tex.image).astype(float)
    for x, y in [(550010.0, 6237790.0), (550090.0, 6237710.0), (550050.0, 6237750.0)]:
        u, v = tex.uv(np.array([[x, y]]))[0]
        px = int(np.clip(u * 400, 0, 399))
        py = int(np.clip((1 - v) * 400, 0, 399))
        assert abs(img[py, px, 0] / 255 - (x - snap.xmin) / snap.width) < 0.02  # JPEG + pixel
        assert abs(img[py, px, 1] / 255 - (y - snap.ymin) / snap.height) < 0.02


def test_texture_never_upsamples_and_caps_size() -> None:
    sc = make_scene(ortho_res=0.25)
    assert sc.ortho is not None
    snap = sc.bbox.snap(0.5)
    assert build_texture(sc.ortho, snap, max_size=64).size == (64, 64)
    assert build_texture(sc.ortho, snap, max_size=8192).size == (400, 400)


def test_texture_smaller_ortho_warns() -> None:
    sc = make_scene()
    assert sc.ortho is not None
    big = Bbox(sc.bbox.xmin - 5, sc.bbox.ymin, sc.bbox.xmax, sc.bbox.ymax)
    tex = build_texture(sc.ortho, big, max_size=100)
    assert tex.warnings and tex.extent.xmin == sc.bbox.xmin
