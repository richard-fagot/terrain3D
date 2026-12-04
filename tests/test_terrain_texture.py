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


def test_texture_is_sensitive_to_half_pixel_shifts() -> None:
    """Damier 1 px de fort contraste : un décalage d'un demi-pixel détruirait la correspondance."""
    from vueterrain.domain import GeoTransform, Raster

    sc = make_scene()
    snap = sc.bbox.snap(0.5)
    n = 400  # 100 m à 0,25 m
    ii, jj = np.indices((n, n))
    chk = (((ii + jj) % 2) * 255).astype(np.uint8)
    ortho = Raster(np.dstack([chk, chk, chk]), GeoTransform(snap.xmin, snap.ymax, 0.25))
    tex = build_texture(ortho, snap, max_size=n, quality=100)
    assert tex.size == (n, n)
    img = np.asarray(tex.image)[..., 0].astype(int)
    assert np.abs(img - chk.astype(int)).mean() < 15  # identité (JPEG q=100)
    # lecture par UV au centre de chaque pixel : la parité du damier est restituée
    rng = np.random.default_rng(42)
    for _ in range(60):
        r, c = rng.integers(2, n - 2, 2)
        x = snap.xmin + (c + 0.5) * 0.25
        y = snap.ymax - (r + 0.5) * 0.25
        u, v = tex.uv(np.array([[x, y]]))[0]
        px, py = int(np.floor(u * n)), int(np.floor((1 - v) * n))
        assert (px, py) == (c, r)
        assert abs(int(img[py, px]) - int(chk[r, c])) < 100
    # décalage d'un demi-pixel (0,125 m) : la même lecture serait fausse
    shifted = build_texture(
        Raster(ortho.data, GeoTransform(snap.xmin + 0.125, snap.ymax, 0.25)), snap, max_size=n
    )
    simg = np.asarray(shifted.image)[..., 0].astype(int)
    assert np.abs(simg - chk.astype(int)).mean() > 40
