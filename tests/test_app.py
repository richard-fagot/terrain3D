"""Application Streamlit (`AppTest`) : rendu, limite de surface, génération + analyse simulées,
sessions. Aucun réseau : `pipeline.acquire` est remplacé par une scène synthétique."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from tests.terrain_fixtures import make_scene
from vueterrain import pipeline as pl
from vueterrain.acquisition import AcquisitionResult
from vueterrain.domain import Session

APP = str(Path(__file__).resolve().parents[1] / "src" / "vueterrain" / "app" / "main.py")
BBOX_100 = "550000,6237700,550100,6237800"


class FakeAcquire:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, bbox, viewpoints_xy=(), far_radius_m=0.0, progress=None, **kw):  # type: ignore[no-untyped-def]
        self.calls += 1
        if progress:
            for f in (0.0, 0.3, 0.6, 1.0):
                progress("fake", f)
        return AcquisitionResult(make_scene(100.0), ["avertissement simulé"], {}, set())


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeAcquire:
    f = FakeAcquire()
    monkeypatch.setattr(pl, "acquire", f)
    return f


def new_app(tmp_path: Path) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=120)
    at.run()
    at.text_input(key="out_dir").set_value(str(tmp_path / "ui")).run()
    return at


def apply_bbox(at: AppTest, text: str) -> None:
    at.text_input(key="manual_bbox").set_value(text)
    at.button(key="btn_apply_bbox").click().run()


def texts(at: AppTest) -> str:
    parts = [e.value for e in at.markdown] + [e.value for e in at.caption]
    parts += [e.value for e in at.error] + [e.value for e in at.success]
    return "\n".join(parts)


def test_renders_with_attributions() -> None:
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    page = texts(at)
    for s in ("Etalab 2.0", "OpenStreetMap", "CC-BY-SA", "Copernicus"):
        assert s in page
    assert at.button(key="btn_generate").disabled  # pas de zone : rien à générer


def test_basemaps_come_from_sources_json() -> None:
    from vueterrain.app import mapview

    bms = mapview.load_basemaps()
    assert set(bms) == {"plan_ign", "ortho_ign", "osm"}
    plan = bms["plan_ign"].url
    assert "GEOGRAPHICALGRIDSYSTEMS.PLANIGNV2" in plan and "TILEMATRIXSET=PM_0_19" in plan
    assert "ORTHOIMAGERY.ORTHOPHOTOS" in bms["ortho_ign"].url
    assert "{z}" in plan and "{x}" in plan and "{y}" in plan
    assert "IGN" in bms["plan_ign"].attribution and "OpenStreetMap" in bms["osm"].attribution


def test_base_map_offers_all_basemaps_with_switcher() -> None:
    from vueterrain.app import mapview

    bms = mapview.load_basemaps()
    html = mapview.build_base_map(bms, (43.22, 1.16), 16, selected="ortho_ign").get_root().render()
    assert "ORTHOIMAGERY.ORTHOPHOTOS" in html and "PLANIGNV2" in html
    assert "L.control.layers" in html
    assert "Satellite" in html
    # le fond choisi est le seul ajouté à la carte au départ
    assert html.index("ORTHOIMAGERY.ORTHOPHOTOS") < html.index("PLANIGNV2")
    single = mapview.build_base_map(bms["plan_ign"], (43.22, 1.16), 16).get_root().render()
    assert "L.control.layers" not in single and "ORTHOIMAGERY" not in single


def test_drawn_bbox_conversion() -> None:
    from vueterrain.app import mapview

    ring = [[1.1550, 43.2230], [1.1570, 43.2230], [1.1570, 43.2240], [1.1550, 43.2240]]
    b = mapview.drawn_bbox([{"geometry": {"type": "Polygon", "coordinates": [ring]}}])
    assert b is not None and 100 < b.width < 200 and 100 < b.height < 200
    assert mapview.drawn_bbox([{"geometry": {"type": "Point", "coordinates": [1, 2]}}]) is None
    assert mapview.drawn_bbox(None) is None


def test_refuses_too_large_bbox(fake: FakeAcquire, tmp_path: Path) -> None:
    at = new_app(tmp_path)
    apply_bbox(at, "550000,6237700,551000,6238700")
    assert any("limite" in e.value and "mémoire" in e.value for e in at.error)
    assert at.button(key="btn_generate").disabled
    assert fake.calls == 0
    # limite réglable
    at.number_input(key="max_side").set_value(1200).run()
    assert not at.button(key="btn_generate").disabled
    assert not any("limite" in e.value for e in at.error)


def test_test_zone_button(tmp_path: Path) -> None:
    at = new_app(tmp_path)
    at.button(key="btn_test_zone").click().run()
    b = at.session_state["session"].bbox
    assert (b.xmin, b.ymin, b.xmax, b.ymax) == (550000.0, 6237700.0, 550200.0, 6237900.0)
    assert not at.button(key="btn_generate").disabled


def test_generate_then_analyze_and_sessions(fake: FakeAcquire, tmp_path: Path) -> None:
    at = new_app(tmp_path)
    apply_bbox(at, BBOX_100)
    # point de vue posé par coordonnées (équivalent du clic carte)
    at.radio(key="mode").set_value("Point de vue").run()
    at.number_input(key="vp_x").set_value(550050.0)
    at.number_input(key="vp_y").set_value(6237750.0)
    at.button(key="btn_add_vp").click().run()
    s: Session = at.session_state["session"]
    assert len(s.viewpoints) == 1 and s.viewpoints[0].sectors[0].az_start == 150.0
    # objet
    at.radio(key="mode").set_value("Objet").run()
    at.number_input(key="obj_x").set_value(550050.0)
    at.number_input(key="obj_y").set_value(6237722.0)
    at.button(key="btn_add_obj").click().run()
    assert len(at.session_state["session"].objects) == 1

    # génération : 1 clic
    at.button(key="btn_generate").click().run()
    assert not at.exception and not at.error
    gen = at.session_state["gen"]
    assert gen is not None and (Path(gen.out_dir) / "terrain.glb").is_file()
    assert fake.calls == 1
    labels = [b.label for b in at.get("download_button")]
    assert "Télécharger GLB" in labels
    # re-clic : pas de recalcul (cache par empreinte)
    at.button(key="btn_generate").click().run()
    assert fake.calls == 1 and any("réutilisé" in i.value for i in at.info)

    # analyse avec heatmap
    at.selectbox(key="heatmap_obj").set_value("abri_jardin")
    at.button(key="btn_analyze").click().run()
    assert not at.exception and not at.error
    ana = at.session_state["ana"]
    assert ana is not None and ana.heatmap is not None and ana.metrics
    assert fake.calls == 1  # la scène reste en mémoire
    assert len(at.dataframe) >= 1
    assert "Télécharger rapport.html" in [b.label for b in at.get("download_button")]
    key = at.session_state["ana_key"]
    at.button(key="btn_analyze").click().run()
    assert at.session_state["ana_key"] == key and any("à jour" in i.value for i in at.info)

    # sessions : enregistrement puis rechargement
    at.button[
        [b.label for b in at.button].index("Enregistrer dans le dossier de sortie")
    ].click().run()
    saved = Path(gen.out_dir) / "session.json"
    assert saved.is_file()
    d = json.loads(saved.read_text())
    assert d["viewpoints"][0]["id"] == "pv1" and d["objects"][0]["id"] == "abri_jardin"
    at.button(key="btn_clear").click().run()
    assert at.session_state["session"].viewpoints == []
    at.text_input(key="session_path").set_value(str(saved))
    at.button(key="btn_load_session").click().run()
    s2: Session = at.session_state["session"]
    assert [v.id for v in s2.viewpoints] == ["pv1"] and [o.id for o in s2.objects] == [
        "abri_jardin"
    ]
    assert s2.bbox is not None and s2.bbox.width == 100.0
    assert at.session_state["ana"] is None  # résultats invalidés au chargement


def test_load_missing_session_reports_error(tmp_path: Path) -> None:
    at = new_app(tmp_path)
    at.text_input(key="session_path").set_value(str(tmp_path / "nope.json"))
    at.button(key="btn_load_session").click().run()
    assert any("introuvable" in e.value for e in at.error)


def test_outside_zone_is_rejected(tmp_path: Path) -> None:
    at = new_app(tmp_path)
    apply_bbox(at, BBOX_100)
    at.radio(key="mode").set_value("Point de vue").run()
    at.number_input(key="vp_x").set_value(551000.0)
    at.button(key="btn_add_vp").click().run()
    assert at.session_state["session"].viewpoints == []
    assert any("hors de la zone" in w.value for w in at.warning)


def test_generation_error_is_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from vueterrain.acquisition import NetworkUnavailableError

    def boom(*a, **k):  # type: ignore[no-untyped-def]
        raise NetworkUnavailableError("réseau absent")

    monkeypatch.setattr(pl, "acquire", boom)
    at = new_app(tmp_path)
    apply_bbox(at, BBOX_100)
    at.button(key="btn_generate").click().run()
    assert not at.exception
    assert any("réseau absent" in e.value for e in at.error)
    assert at.session_state["gen"] is None


# ---------------------------------------------------------------------------------------------
# Événements de carte (st_folium simulé), heatmap, téléchargements, réglages conservés
# ---------------------------------------------------------------------------------------------
class FakeFolium:
    """Remplace `st_folium` : renvoie `out` et mémorise le dernier groupe de calques."""

    def __init__(self) -> None:
        self.out: dict = {}  # type: ignore[type-arg]
        self.fg = None
        self.keys: list[str] = []

    def __call__(self, fmap, **kw):  # type: ignore[no-untyped-def]
        self.fg = kw.get("feature_group_to_add")
        key = kw.get("key", "")
        if self.keys and key != self.keys[-1]:
            self.out = {}  # composant recréé : état frontal remis à zéro
        self.keys.append(key)
        return dict(self.out)


@pytest.fixture
def fmap(monkeypatch: pytest.MonkeyPatch) -> FakeFolium:
    import streamlit_folium

    f = FakeFolium()
    monkeypatch.setattr(streamlit_folium, "st_folium", f)
    return f


def click(f: FakeFolium, lat: float = 43.22305, lng: float = 1.15600) -> None:
    f.out = {"last_clicked": {"lat": lat, "lng": lng}}


def vp_mode(at: AppTest) -> None:
    apply_bbox(at, "550000,6237700,550200,6237900")
    at.radio(key="mode").set_value("Point de vue").run()


def test_click_processed_once_and_stale_click_not_replayed(
    fmap: FakeFolium, tmp_path: Path
) -> None:
    at = new_app(tmp_path)
    apply_bbox(at, "550000,6237700,550200,6237900")
    click(fmap)  # clic en mode « zone » : ignoré, et jamais rejoué après
    at.run()
    assert at.session_state["session"].viewpoints == []
    at.radio(key="mode").set_value("Point de vue").run()
    assert at.session_state["session"].viewpoints == []
    click(fmap, 43.22310, 1.15610)  # nouveau clic : traité une fois malgré les reruns
    at.run()
    at.run()
    assert len(at.session_state["session"].viewpoints) == 1


def test_click_after_clear_and_same_place_is_seen(fmap: FakeFolium, tmp_path: Path) -> None:
    at = new_app(tmp_path)
    vp_mode(at)
    click(fmap)
    at.run()
    assert len(at.session_state["session"].viewpoints) == 1
    key_before = fmap.keys[-1]
    at.button(key="btn_clear").click().run()
    assert at.session_state["session"].viewpoints == []
    assert fmap.keys[-1] != key_before  # composant recréé : événement résiduel effacé
    click(fmap)  # même endroit : nouveau clic légitime
    at.run()
    assert len(at.session_state["session"].viewpoints) == 1
    click(fmap, 43.22320, 1.15620)  # le premier clic suivant n'est pas perdu non plus
    at.run()
    assert len(at.session_state["session"].viewpoints) == 2


def test_drawn_rectangle_not_reapplied_after_manual_bbox(fmap: FakeFolium, tmp_path: Path) -> None:
    ring = [[1.1550, 43.2230], [1.1570, 43.2230], [1.1570, 43.2240], [1.1550, 43.2240]]
    fmap.out = {"all_drawings": [{"geometry": {"type": "Polygon", "coordinates": [ring]}}]}
    at = new_app(tmp_path)
    drawn = at.session_state["session"].bbox
    assert drawn is not None
    apply_bbox(at, BBOX_100)  # saisie manuelle : le dessin obsolète ne doit pas la remplacer
    assert at.session_state["session"].bbox.width == 100.0
    at.run()
    assert at.session_state["session"].bbox.width == 100.0


def test_viewpoint_settings_survive_mode_change_and_sector_label(
    fmap: FakeFolium, tmp_path: Path
) -> None:
    at = new_app(tmp_path)
    vp_mode(at)
    at.radio(key="eye_mode").set_value("Personnalisée").run()
    at.number_input(key="eye_custom").set_value(1.8).run()
    at.slider(key="sector").set_value((10, 80)).run()
    at.checkbox(key="true_north").set_value(True).run()
    at.radio(key="mode").set_value("Objet").run()
    at.radio(key="mode").set_value("Point de vue").run()
    assert at.radio(key="eye_mode").value == "Personnalisée"
    assert at.number_input(key="eye_custom").value == 1.8
    assert at.slider(key="sector").value == (10, 80)
    assert at.checkbox(key="true_north").value is True
    click(fmap)
    at.run()
    v = at.session_state["session"].viewpoints[0]
    assert v.eye_height == 1.8 and v.sectors[0].az_start != 150.0
    assert any("nord vrai, converti L93" in m.value for m in at.markdown)


def test_heatmap_on_map_after_analysis_and_all_downloads(
    fake: FakeAcquire, fmap: FakeFolium, tmp_path: Path
) -> None:
    at = new_app(tmp_path)
    apply_bbox(at, BBOX_100)
    at.radio(key="mode").set_value("Point de vue").run()
    at.number_input(key="vp_x").set_value(550050.0)
    at.number_input(key="vp_y").set_value(6237750.0)
    at.button(key="btn_add_vp").click().run()
    at.radio(key="mode").set_value("Objet").run()
    at.number_input(key="obj_x").set_value(550050.0)
    at.number_input(key="obj_y").set_value(6237722.0)
    at.button(key="btn_add_obj").click().run()
    at.button(key="btn_generate").click().run()
    assert any("Terrain généré" in s.value for s in at.success)  # flash affiché après rerun
    at.selectbox(key="heatmap_obj").set_value("abri_jardin")
    at.button(key="btn_analyze").click().run()
    assert not at.exception and any("Analyse terminée" in s.value for s in at.success)

    def has_heatmap(fg) -> bool:  # type: ignore[no-untyped-def]
        return any(type(c).__name__ == "ImageOverlay" for c in fg._children.values())

    assert fmap.fg is not None and has_heatmap(fmap.fg)
    labels = [b.label for b in at.get("download_button")]
    for want in (
        "Télécharger metadata.json",
        "Télécharger scene_objets.glb",
        "Tout télécharger (zip)",
        "Télécharger import_blender.py",
    ):
        assert want in labels, want


def test_heatmap_summary_and_markers_prefer_best_in_sector(
    fake: FakeAcquire, fmap: FakeFolium, tmp_path: Path
) -> None:
    from vueterrain.domain import CandidatePosition

    at = new_app(tmp_path)
    apply_bbox(at, BBOX_100)
    at.radio(key="mode").set_value("Point de vue").run()
    at.number_input(key="vp_x").set_value(550050.0)
    at.number_input(key="vp_y").set_value(6237750.0)
    at.button(key="btn_add_vp").click().run()
    at.radio(key="mode").set_value("Objet").run()
    at.number_input(key="obj_x").set_value(550050.0)
    at.number_input(key="obj_y").set_value(6237722.0)
    at.button(key="btn_add_obj").click().run()
    at.button(key="btn_generate").click().run()
    at.selectbox(key="heatmap_obj").set_value("abri_jardin")
    at.button(key="btn_analyze").click().run()
    ana = at.session_state["ana"]
    ana.heatmap.best = [
        CandidatePosition(550010.0, 6237710.0, 5.0, 5.0, in_sector=False),
        CandidatePosition(550020.0, 6237720.0, 6.0, 6.0, in_sector=False),
        CandidatePosition(550030.0, 6237730.0, 25.0, 25.0, in_sector=True),
    ]
    ana.heatmap_initial_score = 40.0
    at.run()
    info = " ".join(i.value for i in at.info)
    assert "meilleure position dans le secteur d'intérêt" in info and "25.0" in info
    assert "hors secteur" in info and "5.0" in info

    tips = [
        t.text
        for c in fmap.fg._children.values()
        if type(c).__name__ == "Marker"
        for t in c._children.values()
        if type(t).__name__ == "Tooltip" and "score" in t.text
    ]
    assert len(tips) == 3
    assert sum("Meilleure dans le secteur" in t for t in tips) == 1
    assert sum("hors secteur" in t for t in tips) == 2


def _setup_analysis(at: AppTest) -> None:
    apply_bbox(at, BBOX_100)
    at.radio(key="mode").set_value("Point de vue").run()
    at.number_input(key="vp_x").set_value(550050.0)
    at.number_input(key="vp_y").set_value(6237750.0)
    at.button(key="btn_add_vp").click().run()
    at.radio(key="mode").set_value("Objet").run()
    at.number_input(key="obj_x").set_value(550050.0)
    at.number_input(key="obj_y").set_value(6237722.0)
    at.button(key="btn_add_obj").click().run()
    at.button(key="btn_generate").click().run()


def test_view_relief_controls_and_options(fake: FakeAcquire, tmp_path: Path) -> None:
    at = new_app(tmp_path)
    assert at.radio(key="relief_label").value == "Sol nu (relief du terrain)"
    assert at.radio(key="relief_label").options == [
        "Sol nu (relief du terrain)",
        "Avec arbres et bâti (MNS)",
    ]
    assert at.number_input(key="view_el_min").value == -20.0
    assert at.number_input(key="view_el_max").value == 25.0
    assert at.slider(key="view_margin").value == 5.0
    at.radio(key="relief_label").set_value("Avec arbres et bâti (MNS)").run()
    at.number_input(key="view_el_min").set_value(-30.0)
    at.number_input(key="view_el_max").set_value(40.0).run()
    at.slider(key="view_margin").set_value(12.0).run()
    assert not at.exception
    _setup_analysis(at)
    at.button(key="btn_analyze").click().run()
    assert not at.exception and not at.error
    o = at.session_state["ana_opts"]
    assert (o.relief, o.view_el_min_deg, o.view_el_max_deg, o.view_margin_deg) == (
        "sursol",
        -30.0,
        40.0,
        12.0,
    )
    assert at.session_state["ana"].relief == "sursol"


def test_changing_relief_invalidates_results(fake: FakeAcquire, tmp_path: Path) -> None:
    at = new_app(tmp_path)
    _setup_analysis(at)
    at.button(key="btn_analyze").click().run()
    assert not at.exception and not at.error
    key = at.session_state["ana_key"]
    assert at.session_state["ana"].relief == "sol"
    at.radio(key="relief_label").set_value("Avec arbres et bâti (MNS)").run()
    at.button(key="btn_analyze").click().run()
    assert not at.exception and not at.error
    assert at.session_state["ana_key"] != key
    assert at.session_state["ana"].relief == "sursol"
    assert fake.calls == 2  # anneau intermédiaire différent -> nouvelle scène


def test_results_show_human_views_and_download(fake: FakeAcquire, tmp_path: Path) -> None:
    at = new_app(tmp_path)
    _setup_analysis(at)
    at.button(key="btn_analyze").click().run()
    assert not at.exception and not at.error
    ana = at.session_state["ana"]
    assert ana.view_frames["pv1"]
    caps = [c for i in at.get("image") for c in i.captions]
    avant = [c for c in caps if c.startswith("Avant")]
    apres = [c for c in caps if c.startswith("Après")]
    assert avant and apres and "relief : sol nu" in avant[0] and "-20° à +25°" in avant[0]
    assert caps.index(avant[0]) < caps.index(apres[0])
    assert "Télécharger la vue (après)" in [b.label for b in at.get("download_button")]
    txt = " ".join(str(e.value) for e in [*at.markdown, *at.caption])
    assert "360" not in txt and "zoom" not in txt.lower()


def test_view_caption_real_sector_and_frame() -> None:
    """Légende de la vue : secteur réel normalisé 0–360 (ex. 340°–30°) et cadrage ± marge."""
    from vueterrain.app.main import view_caption
    from vueterrain.domain import Sector
    from vueterrain.viewshed.view import ViewFrame

    opt = pl.PipelineOptions(view_margin_deg=3.0)
    fr = ViewFrame(337.0, 56.0, Sector(340.0, 30.0))
    txt = view_caption(fr, opt, "sol")
    assert "secteur 340°–30°" in txt
    assert "cadrage 337°–33°" in txt and "± 3°" in txt
    assert "393" not in txt
    txt = view_caption(ViewFrame(150.0, 70.0), opt, "sursol")
    assert "cadrage 150°–220°" in txt and "secteur" not in txt


def test_no_deprecated_use_container_width_in_st_calls() -> None:
    import re

    src = Path(APP).read_text(encoding="utf-8")
    starts = [m.start() for m in re.finditer(r"st\.(?:image|dataframe|table)\(", src)]
    calls = [src[i : src.index(")\n", i)] for i in starts]  # jusqu'à la fin de l'appel
    assert calls and not any("use_container_width" in c for c in calls)


def test_placement_tools_grid_and_ghost() -> None:
    from vueterrain.app import mapview
    from vueterrain.app.maptools import GRID_LAYER_NAME, ghost_spec
    from vueterrain.objects import make_object

    bms = mapview.load_basemaps()
    html = mapview.build_base_map(bms, (43.22, 1.16), 16).get_root().render()
    assert GRID_LAYER_NAME in html and "vtL93" in html and "maxZoom" in html
    assert '"max_zoom": 22' in html or '"maxZoom": 22' in html
    obj = make_object("abri_jardin", 550000.0, 6237000.0, rotation_deg=90.0)
    spec = ghost_spec(obj)
    assert spec is not None and spec["color"] == obj.color
    xs = sorted({round(p[0], 3) for p in spec["pts"]})
    ys = sorted({round(p[1], 3) for p in spec["pts"]})
    # abri 3 × 2 m tourné de 90° : emprise 2 m en x, 3 m en y, centrée sur le clic
    assert xs == [-obj.depth / 2, obj.depth / 2] and ys == [-obj.width / 2, obj.width / 2]
    assert ghost_spec(None) is None
    fg = mapview.build_overlays(Session(), ghost=obj, zone_tooltip=False)
    m = mapview.build_base_map(bms, (43.22, 1.16), 16)
    fg.add_to(m)
    assert "window.vtGhost" in m.get_root().render()


def test_lambert93_js_matches_pyproj(tmp_path: Path) -> None:
    import shutil
    import subprocess

    from pyproj import Transformer

    from vueterrain.app.maptools import LAMBERT93_JS

    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent")
    pts = [(43.223504, 1.156199), (50.63, 3.06), (42.5, -1.5), (48.85, 2.35)]
    js = tmp_path / "l93.js"
    js.write_text(
        LAMBERT93_JS
        + f"var P = {json.dumps(pts)};"
        + "console.log(JSON.stringify(P.map(function (p) { var q = vtL93.fwd(p[0], p[1]);"
        + " return [q, vtL93.inv(q[0], q[1])]; })));"
    )
    out = json.loads(subprocess.run([node, str(js)], capture_output=True, text=True).stdout)
    tr = Transformer.from_crs(4326, 2154, always_xy=True)
    for (lat, lon), ((x, y), (lat2, lon2)) in zip(pts, out, strict=True):
        ex, ey = tr.transform(lon, lat)
        assert abs(x - ex) < 1e-3 and abs(y - ey) < 1e-3
        assert abs(lat2 - lat) < 1e-9 and abs(lon2 - lon) < 1e-9
