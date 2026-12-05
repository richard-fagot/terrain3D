"""Analyse de bout en bout (`run_analysis`, rapport) sur scène synthétique, hors réseau."""

from __future__ import annotations

import math
from html.parser import HTMLParser
from pathlib import Path

import numpy as np
import pytest
import rasterio
from PIL import Image

from tests import synthetic
from vueterrain.acquisition import Panoramax360
from vueterrain.analysis import (
    ALL_ATTRIBUTIONS,
    AnalysisResult,
    make_sector,
    render_report,
    run_analysis,
)
from vueterrain.domain import (
    Bbox,
    GeoTransform,
    ImpactParams,
    ObjectShape,
    PanoramaSpec,
    Provenance,
    Raster,
    SceneObject,
    Viewpoint,
)

X0, Y0 = 550_000.0, 6_237_700.0
SPEC = PanoramaSpec(az_res_deg=0.2, el_res_deg=0.2)
PROV_IGN = Provenance(
    "IGN Géoplateforme WMS-R",
    "TEST",
    "https://data.geopf.fr",
    0.5,
    "Licence Ouverte Etalab 2.0",
    "© IGN – Licence Ouverte Etalab 2.0",
)
PROV_COP = Provenance(
    "Copernicus DEM GLO-30",
    "COP",
    "https://copernicus-dem-30m.s3.amazonaws.com",
    30.0,
    "Copernicus",
    "Copernicus DEM © DLR/Airbus",
    fallback_used=True,
    notes=("repli testé",),
)


def _with_prov(r: Raster, *p: Provenance) -> Raster:
    return Raster(r.data, r.transform, r.crs, tuple(p))


@pytest.fixture(scope="module")
def scene():
    """Plaine 100 × 100 m (L93), butte au nord-est, haie au sud, montagne lointaine au sud."""
    bb = Bbox(X0, Y0, X0 + 100, Y0 + 100)
    dtm = synthetic.gaussian_hill(bb, 0.5, X0 + 75, Y0 + 75, 6.0, 6.0, base_z=300.0)
    dsm = Raster(dtm.data.copy(), dtm.transform)
    synthetic.add_block(dsm, X0 + 20, Y0 + 10, X0 + 40, Y0 + 12, 3.0)
    far, _ = synthetic.cone_at_distance(
        8000.0, 190.0, 1500.0, 3000.0, res=50.0, origin=(X0 + 50, Y0 + 50), margin_m=2000.0
    )
    far.data += np.float32(300.0)
    rgb = np.zeros((500, 500, 3), np.uint8)
    rgb[..., 1] = 140
    rgb[::20] = (200, 190, 150)
    ortho = Raster(rgb, GeoTransform(X0, Y0 + 100, 0.2))
    s = synthetic.make_scene(
        _with_prov(dtm, PROV_IGN),
        _with_prov(dsm, PROV_IGN),
        _with_prov(far, PROV_IGN, PROV_COP),
        _with_prov(ortho, PROV_IGN),
    )
    mid = synthetic.flat(Bbox.around(X0 + 50, Y0 + 50, 1000.0), 5.0, 300.0)
    s.mid_dems = (_with_prov(mid, PROV_IGN),)
    s.warnings = ("MNS : 3 px comblés (test)",)
    return s


@pytest.fixture(scope="module")
def photo(tmp_path_factory) -> Panoramax360:
    p = tmp_path_factory.mktemp("pmx") / "photo.jpg"
    Image.new("RGB", (800, 400), (120, 160, 210)).save(p)
    return Panoramax360(
        id="0000-test",
        api="https://api.panoramax.xyz/api",
        x=X0 + 60,
        y=Y0 + 40,
        distance_m=14.1,
        datetime="2024-05-01T10:00:00Z",
        license="CC-BY-SA-4.0",
        license_url=None,
        producer="testeur",
        azimuth=180.0,
        size=(800, 400),
        asset_url="https://panoramax.openstreetmap.fr/x.jpg",
        path=p,
        attribution="Panoramax – CC-BY-SA 4.0",
    )


@pytest.fixture(scope="module")
def result(scene, photo, tmp_path_factory) -> AnalysisResult:
    out = tmp_path_factory.mktemp("analyse")
    vp = Viewpoint("terrasse", X0 + 50, Y0 + 50, 1.10, sectors=(make_sector(150, 240),))
    a = math.radians(195.0)
    abri = SceneObject(
        "abri",
        ObjectShape.BOX,
        X0 + 50 + 15 * math.sin(a),
        Y0 + 50 + 15 * math.cos(a),
        height=2.3,
        width=3.0,
        depth=2.0,
        rotation_deg=195.0,
        name="Abri",
    )
    steps: list[tuple[str, float]] = []
    res = run_analysis(
        scene,
        [vp],
        [abri],
        out,
        heatmap_for="abri",
        panoramax={"terrasse": photo},
        progress=lambda s, f: steps.append((s, f)),
        spec=SPEC,
    )
    fr = [f for _, f in steps]
    assert fr[-1] == 1.0 and fr == sorted(fr)
    return res


def test_make_sector_uses_params_falloff():
    s = make_sector(150, 240, ImpactParams(sector_falloff_deg=12.0), "Pyrénées")
    assert (s.az_start, s.az_end, s.falloff_deg, s.label) == (150.0, 240.0, 12.0, "Pyrénées")
    assert make_sector(0, 10).falloff_deg == ImpactParams().sector_falloff_deg


def test_files_produced(result):
    out = result.out_dir
    for name in (
        "horizon_terrasse.csv",
        "horizon_terrasse.png",
        "vue_terrasse_avant.png",
        "vue_terrasse_apres.png",
        "vue_terrasse_diff.png",
        "panorama_buffers.npz",
        "heatmap_abri.tif",
        "heatmap_abri.png",
        "panoramax_controle.jpg",
        "rapport.html",
    ):
        assert (out / name).is_file(), name
    assert all(p.is_file() for p in result.files.values())
    for old in ("panorama_avant.png", "panorama_apres.png", "panorama_secteur.png"):
        assert not (out / old).exists(), old  # 360° et zoom secteur supprimés (ADR 0011)
    assert result.files["vue_avant:terrasse"] == out / "vue_terrasse_avant.png"
    assert {"vue_apres:terrasse", "vue_diff:terrasse"} <= set(result.files)
    z = np.load(out / "panorama_buffers.npz")
    assert z["depth_avant"].shape == (SPEC.height, SPEC.width)
    assert (z["ids_apres"] == 100).any() and not (z["ids_avant"] == 100).any()
    with Image.open(out / "vue_terrasse_avant.png") as im:
        # secteur 150-240 + 2 × 5° de marge, 0,045°/px ; relief consigné dans les métadonnées
        assert im.width == round(100 / 0.045) and "Etalab" in im.info["Copyright"]
        assert im.height > round(45 / 0.045) and im.info["Relief"] == "sol"
    csv = (out / "horizon_terrasse.csv").read_text(encoding="utf-8")
    assert "Copernicus" in csv and "Etalab" in csv


def test_ground_and_base_placed(result, scene):
    vp = result.viewpoints[0]
    assert vp.ground_z == pytest.approx(scene.ground_z(vp.x, vp.y))
    o = result.objects[0]
    assert o.base_z == pytest.approx(scene.ground_z(o.x, o.y))


def test_metrics_and_far_relief(result):
    m = result.metrics_for("abri")[0]
    assert m.visible and m.score > 0 and m.sector_weight_mean > 0.9
    hz = result.per_viewpoint["terrasse"].horizon
    k = int(np.argmax(hz.elevations_deg))
    assert hz.azimuths_deg[k] == pytest.approx(190.0, abs=1.0)
    assert hz.distances_m[k] == pytest.approx(8000.0, abs=100.0)
    ref = result.per_viewpoint["terrasse"].reference
    assert (ref.ids == 3).sum() > 100  # relief lointain rendu (FAR_HORIZON)


def test_heatmap_geotiff_and_better_than_initial(result):
    hm = result.heatmap
    assert hm is not None and len(hm.best) in (5, 6)
    with rasterio.open(result.out_dir / "heatmap_abri.tif") as ds:
        assert ds.crs.to_epsg() == 2154
        data = ds.read(1)
        assert np.isnan(data).any() and np.nanmax(data) <= 100.0 and np.nanmin(data) >= 0.0
        assert "VUETERRAIN_ATTRIBUTION" in ds.tags()
    assert hm.excluded_reasons.get("sursol", 0) > 0
    best = hm.best[0].validated_score
    assert best is not None and best < result.heatmap_initial_score


def test_panoramax_check(result, photo):
    c = result.panoramax[0]
    assert c.photo_id == photo.id and c.heading_deg == 180.0
    assert c.horizon.viewpoint_id.startswith("photo_")
    with Image.open(c.path) as im:
        assert im.size == (800, 400)


def test_no_photo_is_normal(scene, tmp_path):
    vp = Viewpoint("pv", X0 + 50, Y0 + 50)
    res = run_analysis(
        scene,
        [vp],
        [],
        tmp_path,
        panoramax={"pv": None},
        spec=PanoramaSpec(az_res_deg=1.0, el_res_deg=1.0),
    )
    assert any("aucune photo" in n for n in res.notes)
    assert res.heatmap is None and res.metrics == []
    assert "Aucune photo 360°" in (tmp_path / "rapport.html").read_text(encoding="utf-8")


def test_viewpoint_outside_grid_warning(scene, tmp_path):
    vp = Viewpoint("loin", X0 + 400, Y0 + 50)
    res = run_analysis(
        scene,
        [vp],
        [],
        tmp_path,
        write_report=False,
        spec=PanoramaSpec(az_res_deg=1.0, el_res_deg=1.0),
    )
    assert res.viewpoints[0].ground_z is not None  # lu sur le relief lointain
    assert any("hors de la grille" in w for w in res.warnings)


class _Checker(HTMLParser):
    VOID = {"meta", "img", "br", "hr", "link", "input"}

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.errors: list[str] = []
        self.imgs = 0

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            self.imgs += 1
        if tag not in self.VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"</{tag}> inattendu (pile {self.stack[-3:]})")
        else:
            self.stack.pop()


def test_report_html_valid_and_complete(result):
    text = Path(result.report).read_text(encoding="utf-8")
    assert text.startswith("<!DOCTYPE html>")
    chk = _Checker()
    chk.feed(text)
    assert not chk.errors and not chk.stack
    assert chk.imgs >= 6
    assert "data:image/jpeg;base64," in text  # autonome
    for att in ALL_ATTRIBUTIONS:
        assert att in text
    assert "MNS : 3 px comblés (test)" in text  # avertissement de la scène
    assert "repli testé" in text and "Copernicus DEM GLO-30" in text  # provenance
    assert "abri" in text and "Score" in text


def test_report_relative_links(result):
    html = render_report(result, result.out_dir, embed_images=False)
    assert "src='vue_terrasse_avant.png'" in html and "base64" not in html
    assert "panorama_avant" not in html and "Vue humaine" in html


def test_csv_and_report_document_grid_north(result):
    csv = (result.out_dir / "horizon_terrasse.csv").read_text(encoding="utf-8")
    assert "NORD DU QUADRILLAGE LAMBERT-93" in csv
    assert "meridian_convergence_deg: -1.3" in csv and "dem_cascade:" in csv
    text = Path(result.report).read_text(encoding="utf-8")
    assert "nord du quadrillage Lambert-93" in text and "Limites et précision" in text
    assert "Rendu 2,5D" in text and "Copernicus DEM" in text and "Anneau intermédiaire" in text
    assert "Marge d'occlusion" in text and "Visible (sans pondération)" in text
    assert "œuvre dérivée" in text
    assert result.convergence_deg["terrasse"] == pytest.approx(-1.338, abs=0.01)


def test_default_cascade_uses_mid_dems(result):
    roles = [r.role for r in result.rings]
    assert roles == ["Scène (zone proche)", "Anneau intermédiaire", "Relief lointain"]
    assert result.rings[1].resolution_m == 5.0


def test_no_network_during_run_analysis(scene, photo, tmp_path, monkeypatch):
    import socket

    def forbidden(*args, **kwargs):
        raise AssertionError("accès réseau interdit pendant run_analysis")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    vp = Viewpoint("pv", X0 + 50, Y0 + 50, sectors=(make_sector(150, 240),))
    obj = SceneObject("o", ObjectShape.BOX, X0 + 50, Y0 + 30, 2.0, 2.0, 2.0)
    res = run_analysis(
        scene,
        [vp],
        [obj],
        tmp_path,
        heatmap_for="o",
        panoramax={"pv": photo},
        spec=PanoramaSpec(az_res_deg=1.0, el_res_deg=1.0),
    )
    assert res.report is not None and res.report.is_file()


def test_panoramax_overlay_geometry(tmp_path):
    """Cône à 190° (quadrillage) vu d'une photo de cap 180° (nord vrai) au point test :
    le sommet de la ligne rouge tombe à la colonne de l'azimut quadrillage 190°, avec le cap
    converti au quadrillage (180° vrai = 181,34° L93), et non à celle sans correction."""
    from vueterrain.analysis import panoramax_control

    px, py = 550_100.0, 6_237_800.0
    dem, _ = synthetic.cone_at_distance(3000.0, 190.0, 600.0, 800.0, res=10.0, origin=(px, py))
    W = 3600
    path = tmp_path / "p.jpg"
    Image.new("RGB", (W, W // 2), (0, 0, 0)).save(path)
    ph = Panoramax360(
        id="geo",
        api="",
        x=px,
        y=py,
        distance_m=0.0,
        datetime=None,
        license="CC-BY-SA-4.0",
        license_url=None,
        producer=None,
        azimuth=180.0,
        size=(W, W // 2),
        asset_url="",
        path=path,
        attribution="Panoramax – CC-BY-SA 4.0",
    )
    chk = panoramax_control(ph, [dem], tmp_path / "out.png", camera_height_m=1.0)
    assert chk.heading_grid_deg == pytest.approx(181.338, abs=0.01)
    arr = np.asarray(Image.open(chk.path).convert("RGB")).astype(int)
    red = (arr[..., 0] > 200) & (arr[..., 1] < 60) & (arr[..., 2] < 60)
    rows = np.where(red.any(axis=0), np.argmax(red, axis=0), 10**6)
    rows[: W // 10] = 10**6  # ignorer la légende éventuelle
    col = int(np.argmin(rows))
    expected = (190.0 - 181.338 + 180.0) / 360.0 * W - 0.5
    uncorrected = (190.0 - 180.0 + 180.0) / 360.0 * W - 0.5
    assert col == pytest.approx(expected, abs=2.0)
    assert abs(col - uncorrected) > 10
    assert chk.conclusive  # photo au PV, relief net (> 0,5°)


def test_panoramax_far_photo_not_conclusive(scene, photo, tmp_path):
    from dataclasses import replace

    from vueterrain.analysis import panoramax_control

    far = replace(photo, distance_m=5251.6)
    chk = panoramax_control(far, [scene.far_dem], tmp_path / "c.jpg")
    assert not chk.conclusive and "non concluant" in chk.verdict and "5.25 km" in chk.verdict


def test_relief_sol_by_default_keeps_surface_exclusion(result):
    """Relief « sol » par défaut ; la heatmap exclut quand même la haie (vrai MNS)."""
    assert result.relief == "sol"
    assert result.heatmap is not None and result.heatmap.excluded_reasons.get("sursol", 0) > 0
    ids = result.per_viewpoint["terrasse"].reference.ids
    assert not (ids == 2).any()  # aucun pixel ABOVE_GROUND en mode sol
    text = Path(result.report).read_text(encoding="utf-8")
    assert "sol nu" in text


def test_relief_sursol_and_view_parameters(scene, tmp_path):
    vp = Viewpoint("pv", X0 + 50, Y0 + 50, 1.10)  # sans secteur : 90° plein sud
    res = run_analysis(
        scene,
        [vp],
        [],
        tmp_path,
        spec=SPEC,
        relief="sursol",
        view_el_min_deg=-10.0,
        view_el_max_deg=15.0,
        write_report=False,
    )
    assert res.relief == "sursol"
    assert (res.per_viewpoint["pv"].reference.ids == 2).any()  # la haie est rendue
    (f,) = res.view_frames["pv"]
    assert f.center_deg == pytest.approx(180.0) and f.az_span_deg == pytest.approx(90.0)
    with Image.open(res.files["vue_avant:pv"]) as im:
        assert im.width == 2000 and im.height > round(25 / 0.045)
    assert "vue_diff:pv" not in res.files  # pas d'objet : pas d'image de différence


@pytest.mark.parametrize(
    "kw", [{"view_el_min_deg": 5.0}, {"view_el_max_deg": 70.0}, {"relief": "mns"}]
)
def test_run_analysis_rejects_bad_view_params(scene, tmp_path, kw):
    with pytest.raises(ValueError):
        run_analysis(scene, [Viewpoint("pv", X0 + 50, Y0 + 50)], [], tmp_path, **kw)
