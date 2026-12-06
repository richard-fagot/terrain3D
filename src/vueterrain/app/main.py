"""VueTerrain : application Streamlit, page unique.

Lancer : `uv run streamlit run src/vueterrain/app/main.py`

Toute la logique métier passe par `vueterrain.pipeline` ; ce module ne fait que de
l'interface : carte, formulaires, progression, résultats, téléchargements, sessions.
Les calculs longs (génération, analyse) sont mémorisés par empreinte de session
(`pipeline.session_digest`) : un clic sur la carte ou un réglage d'affichage ne relance rien.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import streamlit as st
from streamlit_folium import st_folium

from vueterrain import __version__
from vueterrain import pipeline as pl
from vueterrain.app import mapview
from vueterrain.domain import (
    EYE_HEIGHT_SEATED,
    EYE_HEIGHT_STANDING,
    Bbox,
    SceneObject,
    Session,
)
from vueterrain.objects import CATALOG, import_mesh_object, make_object, place_on_terrain

MODE_ZONE = "Dessiner la zone"
MODE_VP = "Point de vue"
MODE_OBJ = "Objet"
MODES = (MODE_ZONE, MODE_VP, MODE_OBJ)
MESH_KEY = "__mesh__"
EYE_MODES = {
    "Assis (1,10 m)": EYE_HEIGHT_SEATED,
    "Debout (1,65 m)": EYE_HEIGHT_STANDING,
    "Personnalisée": None,
}
DEFAULT_OUT_DIR = "out/ui"
ss = st.session_state


# ---------------------------------------------------------------------------------------------
# État
# ---------------------------------------------------------------------------------------------
def init_state() -> None:
    defaults: dict[str, Any] = {
        "session": Session(),
        "scene": None,
        "scene_key": None,
        "gen": None,
        "gen_key": None,
        "ana": None,
        "ana_key": None,
        "ana_opts": None,
        "hm_overlay": None,
        "hm_overlay_key": None,
        "zip_cache": {},
        "last_click_sig": None,
        "last_rect_sig": None,
        "last_drawings_sig": None,
        "map_nonce": 0,
        # réglages de point de vue conservés hors widgets (un widget non rendu perd son état)
        "keep_eye_mode": next(iter(EYE_MODES)),
        "keep_eye_custom": 1.4,
        "keep_sector_on": True,
        "keep_sector": (150, 240),
        "keep_sector_wrap": False,
        "keep_true_north": False,
        "last_upload_id": None,
        "flash": [],
        "map_init": None,
        "mode": MODE_ZONE,
        "max_side": int(pl.DEFAULT_MAX_SIDE_M),
        "out_dir": DEFAULT_OUT_DIR,
        "basemap": mapview.PLAN_KEY,
    }
    for k, v in defaults.items():
        ss.setdefault(k, v)
    if ss.map_init is None:
        ss.map_init = _default_map_init(ss.session)


def _default_map_init(session: Session) -> tuple[float, float, int]:
    if session.bbox is not None:
        lat, lon = pl.l93_to_wgs84(*session.bbox.center)
        return (lat, lon, 16)
    try:
        lon, lat = mapview.load_sources().raw["test_zone"]["point_wgs84_lonlat"]
    except (KeyError, FileNotFoundError):
        lat, lon = 46.6, 2.5
        return (lat, lon, 6)
    return (float(lat), float(lon), 16)


@st.cache_resource
def basemaps() -> dict[str, mapview.Basemap]:
    return mapview.load_basemaps()


def flash(kind: str, msg: str) -> None:
    ss.flash.append((kind, msg))


def invalidate_results() -> None:
    ss.ana = None
    ss.ana_key = None
    ss.ana_opts = None


def current_session() -> Session:
    s: Session = ss.session
    return s


RELIEF_SOL = "Sol nu (relief du terrain)"
RELIEF_SURSOL = "Avec arbres et bâti (MNS)"
RELIEF_LABELS = {RELIEF_SOL: "sol", RELIEF_SURSOL: "sursol"}


def options() -> pl.PipelineOptions:
    auto = bool(ss.get("adv_auto", True))
    return pl.PipelineOptions(
        max_side_m=float(ss.max_side),
        max_error_m=None if auto else float(ss.get("adv_err", 0.5)),
        near_radius_m=None if auto else float(ss.get("adv_near", 60.0)),
        mid_radius_m=None if ss.get("adv_mid", True) else 0.0,
        relief=RELIEF_LABELS.get(str(ss.get("relief_label", RELIEF_SOL)), "sol"),
        view_el_min_deg=float(ss.get("view_el_min", pl.DEFAULT_VIEW_EL_MIN_DEG)),
        view_el_max_deg=float(ss.get("view_el_max", pl.DEFAULT_VIEW_EL_MAX_DEG)),
        view_margin_deg=float(ss.get("view_margin", pl.DEFAULT_VIEW_MARGIN_DEG)),
    )


def bbox_message(bbox: Bbox | None) -> str | None:
    return None if bbox is None else pl.surface_limit_message(bbox, float(ss.max_side))


def set_bbox(bbox: Bbox) -> None:
    s = current_session()
    s.bbox = bbox
    ss.last_rect_sig = bbox.cache_key()


# ---------------------------------------------------------------------------------------------
# Callbacks (exécutés avant le rerun : peuvent modifier l'état des widgets)
# ---------------------------------------------------------------------------------------------
def cb_apply_manual_bbox() -> None:
    text = str(ss.get("manual_bbox", ""))
    crs = str(ss.get("manual_crs", "EPSG:2154"))
    try:
        vals = [float(p) for p in text.split(",")]
        if len(vals) != 4 or not (vals[2] > vals[0] and vals[3] > vals[1]):
            raise ValueError("xmin,ymin,xmax,ymax avec xmin < xmax et ymin < ymax attendus")
        set_bbox(pl.bbox_to_l93(vals[0], vals[1], vals[2], vals[3], crs))
        ss.map_init = _default_map_init(current_session())
    except ValueError as e:
        flash("error", f"Rectangle invalide : {e}")


def cb_test_zone() -> None:
    src = mapview.load_sources()
    set_bbox(Bbox(*src.test_zone_bbox))
    ss.map_init = _default_map_init(current_session())


def cb_recenter() -> None:
    try:
        lat, lon = (float(p) for p in str(ss.get("center_text", "")).replace(";", ",").split(","))
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError
        ss.map_init = (lat, lon, 16)
    except ValueError:
        flash("error", "Centrage : « latitude, longitude » en degrés décimaux attendus")


def load_session_obj(session: Session) -> None:
    ss.session = session
    ss.scene = ss.scene_key = ss.gen = ss.gen_key = None
    ss.zip_cache = {}
    ss.last_rect_sig = session.bbox.cache_key() if session.bbox else None
    invalidate_results()
    if session.output_dir and session.output_dir != "out":
        ss.out_dir = session.output_dir
    ss.map_init = _default_map_init(session)
    ss.heatmap_obj = "(aucune)"
    reset_map_events()


def cb_load_session_path() -> None:
    path = str(ss.get("session_path", "")).strip()
    try:
        load_session_obj(pl.load_session(path))
        flash("success", f"Session chargée : {path}")
    except FileNotFoundError:
        flash("error", f"Fichier de session introuvable : {path}")
    except ValueError as e:
        flash("error", str(e))


def cb_save_session_to_out() -> None:
    p = pl.save_session(current_session(), Path(ss.out_dir) / pl.SESSION_NAME)
    flash("success", f"Session enregistrée : {p}")


def cb_delete_viewpoint(vp_id: str) -> None:
    s = current_session()
    s.viewpoints = [v for v in s.viewpoints if v.id != vp_id]
    invalidate_results()


def cb_delete_object(obj_id: str) -> None:
    s = current_session()
    s.objects = [o for o in s.objects if o.id != obj_id]
    if ss.get("heatmap_obj") == obj_id:
        ss.heatmap_obj = "(aucune)"
    invalidate_results()


def reset_map_events() -> None:
    """Nouvelle instance du composant carte : plus d'événement résiduel, le prochain clic
    (même au même endroit) est donc toujours vu comme nouveau."""
    ss.map_nonce += 1
    ss.last_click_sig = ss.last_drawings_sig = None


def cb_clear_items() -> None:
    s = current_session()
    s.viewpoints, s.objects = [], []
    ss.heatmap_obj = "(aucune)"
    invalidate_results()
    reset_map_events()


def process_upload() -> None:
    """Session JSON téléversée (traitée avant l'instanciation des widgets qu'elle modifie)."""
    up = ss.get("session_upload")
    if up is None or ss.last_upload_id == up.file_id:
        return
    ss.last_upload_id = up.file_id
    try:
        load_session_obj(Session.from_dict(json.loads(up.getvalue().decode("utf-8"))))
        flash("success", f"Session chargée : {up.name}")
    except (ValueError, KeyError, TypeError) as e:
        flash("error", f"Session invalide ({up.name}) : {e!r}")


# ---------------------------------------------------------------------------------------------
# Ajout de points de vue / objets (clic carte ou coordonnées saisies)
# ---------------------------------------------------------------------------------------------
def _inside_zone(x: float, y: float) -> str | None:
    """None si (x, y) est dans la zone ; sinon le message d'erreur."""
    b = current_session().bbox
    if b is None:
        return "Tracez d'abord la zone (rectangle) avant de poser des éléments."
    if not b.contains(x, y):
        return "Point hors de la zone : posez les points de vue et objets dans le rectangle."
    return None


def eye_height() -> float:
    preset = EYE_MODES.get(str(ss.get("keep_eye_mode", "Assis (1,10 m)")))
    return preset if preset is not None else float(ss.get("keep_eye_custom", 1.4))


def add_viewpoint(x: float, y: float) -> None:
    err = _inside_zone(x, y)
    if err:
        flash("warning", err)
        return
    s = current_session()
    sector = None
    if ss.get("keep_sector_on", True):
        a0, a1 = ss.get("keep_sector", (150, 240))
        wrap = ss.get("keep_sector_wrap", False)
        sector = (float(a1), float(a0)) if wrap else (float(a0), float(a1))
    vp_id = pl.unique_id(f"pv{len(s.viewpoints) + 1}", [v.id for v in s.viewpoints])
    s.viewpoints.append(
        pl.make_viewpoint(
            vp_id,
            round(x, 1),
            round(y, 1),
            eye_height(),
            sector,
            true_north=bool(ss.get("keep_true_north", False)),
        )
    )
    invalidate_results()


def catalog_object(kind: str, x: float, y: float, oid: str) -> SceneObject:
    """Objet du catalogue avec les réglages courants du panneau Objet."""
    tpl = CATALOG[kind]
    h = float(ss.get(f"obj_h_{kind}", tpl.height))
    over: dict[str, Any] = {
        "rotation_deg": float(ss.get("obj_rot", 0.0)),
        "color": str(ss.get(f"obj_color_{kind}", tpl.color)),
        "height": h,
    }
    if tpl.radius:
        over["radius"] = float(ss.get(f"obj_r_{kind}", tpl.radius))
    else:
        over["width"] = float(ss.get(f"obj_w_{kind}", tpl.width))
        over["depth"] = float(ss.get(f"obj_d_{kind}", tpl.depth))
    return make_object(kind, x, y, id=oid, **over)


def ghost_object() -> SceneObject | None:
    """Aperçu de l'objet à poser (mode Objet, objet du catalogue) ; None sinon."""
    if ss.get("mode") != MODE_OBJ:
        return None
    kind = str(ss.get("obj_kind", next(iter(CATALOG))))
    if kind not in CATALOG:
        return None
    try:
        return catalog_object(kind, 0.0, 0.0, "apercu")
    except ValueError:
        return None


def add_object(x: float, y: float) -> None:
    err = _inside_zone(x, y)
    if err:
        flash("warning", err)
        return
    s = current_session()
    kind = str(ss.get("obj_kind", next(iter(CATALOG))))
    oid = pl.unique_id(kind if kind != MESH_KEY else "objet", [o.id for o in s.objects])
    rot = float(ss.get("obj_rot", 0.0))
    color = str(ss.get("obj_color", "#8B5A2B"))
    x, y = round(x, 1), round(y, 1)
    try:
        if kind == MESH_KEY:
            up = ss.get("obj_upload")
            if up is None:
                flash("warning", "Choisissez d'abord un fichier glTF/GLB/OBJ.")
                return
            updir = Path(ss.out_dir) / "uploads"
            updir.mkdir(parents=True, exist_ok=True)
            path = (updir / Path(up.name).name).resolve()
            path.write_bytes(up.getvalue())
            h = float(ss.get("obj_mesh_h", 0.0))
            obj = import_mesh_object(
                path, oid, x, y, target_height=h or None, rotation_deg=rot, name=Path(up.name).stem
            )
            obj = replace(obj, color=color)
        else:
            obj = catalog_object(kind, x, y, oid)
    except (ValueError, OSError) as e:
        flash("error", f"Objet invalide : {e}")
        return
    s.objects.append(obj)
    invalidate_results()


# ---------------------------------------------------------------------------------------------
# Panneaux
# ---------------------------------------------------------------------------------------------
def view_panel() -> None:
    """Relief et champ de la vue humaine (ADR 0011) : alimentent `options()`."""
    st.subheader("Vue et relief")
    st.radio(
        "Relief",
        list(RELIEF_LABELS),
        key="relief_label",
        help=(
            "Sol nu : relief du sol seul (MNT), arbres et bâti ignorés pour la vue et le score. "
            "Avec arbres et bâti : MNS (canopée et toits)."
        ),
    )
    c1, c2 = st.columns(2)
    c1.number_input(
        "Bas (°)", -60.0, -1.0, pl.DEFAULT_VIEW_EL_MIN_DEG, 1.0, key="view_el_min", format="%.0f"
    )
    c2.number_input(
        "Haut (°)", 1.0, 60.0, pl.DEFAULT_VIEW_EL_MAX_DEG, 1.0, key="view_el_max", format="%.0f"
    )
    st.caption("Champ vertical de la vue : de -60° à 0° en bas, de 0° à +60° en haut.")
    st.slider(
        "Marge latérale autour du secteur (°)",
        0.0,
        30.0,
        pl.DEFAULT_VIEW_MARGIN_DEG,
        1.0,
        key="view_margin",
    )


def sidebar() -> None:
    with st.sidebar:
        st.header("Réglages")
        st.number_input(
            "Côté max de la zone (m)",
            min_value=50,
            max_value=5000,
            step=50,
            key="max_side",
            help=(
                "Limite de surface : au-delà, le volume LiDAR HD (pixels de 50 cm), le temps de "
                "maillage et la mémoire deviennent trop importants. Réglable, à vos risques."
            ),
        )
        bms = basemaps()
        st.radio(
            "Fond de carte",
            list(bms),
            key="basemap",
            format_func=lambda k: bms[k].label,
            help="Fond affiché au départ ; il se change aussi sur la carte (sélecteur en haut à "
            "droite). La vue satellite aide à placer points de vue et objets.",
        )
        st.text_input("Dossier de sortie", key="out_dir")
        view_panel()
        with st.expander("Avancé"):
            st.checkbox(
                "Maillage automatique (erreur 1,0 m au-delà de 400 m de côté, sinon 0,5 m)",
                value=True,
                key="adv_auto",
            )
            if not ss.get("adv_auto", True):
                st.number_input("Erreur verticale max (m)", 0.1, 5.0, 0.5, 0.1, key="adv_err")
                st.number_input("Rayon de détail (m)", 10.0, 200.0, 60.0, key="adv_near")
            st.checkbox("Anneau intermédiaire de 2 km (plus lent à froid)", True, key="adv_mid")
            st.checkbox("Contrôle Panoramax (réseau, optionnel)", False, key="adv_pano")
        st.subheader("Centrer la carte")
        st.text_input("latitude, longitude", key="center_text", placeholder="43.2235, 1.1562")
        st.button("Centrer", key="btn_center", on_click=cb_recenter)
        st.subheader("Sessions")
        st.download_button(
            "Enregistrer la session (JSON)",
            data=json.dumps(current_session().to_dict(), indent=2, ensure_ascii=False),
            file_name="session.json",
            mime="application/json",
            on_click="ignore",
            key="dl_session_side",
        )
        st.button("Enregistrer dans le dossier de sortie", on_click=cb_save_session_to_out)
        st.text_input("Charger une session (chemin)", key="session_path")
        st.button("Charger", key="btn_load_session", on_click=cb_load_session_path)
        st.file_uploader("…ou téléverser un JSON", type=["json"], key="session_upload")
        st.divider()
        st.caption(
            "Attributions : "
            + " · ".join(mapview.FOOTER_ATTRIBUTIONS)
            + f" · VueTerrain {__version__}"
        )


def zone_panel() -> None:
    s = current_session()
    st.caption(
        "Outil rectangle de la carte (icône carré, puis glisser) : 2 clics pour dessiner la zone."
    )
    b = s.bbox
    if b is not None:
        msg = bbox_message(b)
        st.metric("Surface", f"{b.width:.0f} × {b.height:.0f} m", f"{b.area / 1e4:.2f} ha")
        if msg:
            st.error(msg)
        else:
            st.success(f"Zone acceptée (limite {ss.max_side:g} × {ss.max_side:g} m).")
            warm, cold = pl.estimate_duration_s(b, options())
            st.caption(
                f"Durée estimée de la génération : ≈ {warm:.0f} s (données en cache) à "
                f"≈ {cold:.0f} s (premier téléchargement)."
            )
    with st.expander("Saisie manuelle de la zone"):
        st.text_input(
            "xmin,ymin,xmax,ymax", key="manual_bbox", placeholder="550000,6237700,550200,6237900"
        )
        st.radio("CRS", ["EPSG:2154", "EPSG:4326"], key="manual_crs", horizontal=True)
        st.button("Appliquer le rectangle", key="btn_apply_bbox", on_click=cb_apply_manual_bbox)
        st.button(
            "Utiliser la zone test (Haute-Garonne)", key="btn_test_zone", on_click=cb_test_zone
        )


def viewpoint_panel() -> None:
    st.caption("Cliquez sur la carte, dans le rectangle, pour poser un point de vue.")
    modes = list(EYE_MODES)
    ss.keep_eye_mode = st.radio(
        "Hauteur d'œil", modes, index=modes.index(ss.keep_eye_mode), key="eye_mode", horizontal=True
    )
    if ss.keep_eye_mode == "Personnalisée":
        ss.keep_eye_custom = st.number_input(
            "Hauteur d'œil (m)", 0.3, 50.0, float(ss.keep_eye_custom), 0.05, key="eye_custom"
        )
    ss.keep_sector_on = st.checkbox(
        "Secteur d'intérêt", value=bool(ss.keep_sector_on), key="sector_on"
    )
    if ss.keep_sector_on:
        ss.keep_sector = st.slider(
            "Azimuts du secteur (°, sens horaire)",
            0,
            360,
            tuple(ss.keep_sector),
            key="sector",
        )
        ss.keep_sector_wrap = st.checkbox(
            "Secteur franchissant le nord (de l'azimut max vers le min)",
            value=bool(ss.keep_sector_wrap),
            key="sector_wrap",
        )
        ss.keep_true_north = st.checkbox(
            "Azimuts en nord vrai", value=bool(ss.keep_true_north), key="true_north"
        )
        b = current_session().bbox
        gamma_txt = ""
        if b is not None:
            from vueterrain.analysis import meridian_convergence_deg

            gamma_txt = f" γ ≈ {meridian_convergence_deg(*b.center):+.2f}° au centre de la zone."
        st.caption(
            "Par défaut les azimuts sont ceux du quadrillage Lambert-93 (nord L93) ; la case "
            "« nord vrai » les convertit (azimut vrai = azimut L93 + γ)." + gamma_txt
        )
    with st.expander("Saisie par coordonnées Lambert-93"):
        b = current_session().bbox
        cx, cy = b.center if b else (0.0, 0.0)
        x = st.number_input("x (m)", value=float(round(cx, 1)), key="vp_x", format="%.1f")
        y = st.number_input("y (m)", value=float(round(cy, 1)), key="vp_y", format="%.1f")
        if st.button("Ajouter ce point de vue", key="btn_add_vp"):
            add_viewpoint(x, y)
            st.rerun()


def object_panel() -> None:
    st.caption(
        "Cliquez sur la carte, dans le rectangle, pour poser l'objet : l'aperçu transparent "
        "montre l'emprise, centrée sur le point cliqué. Pied posé au point le plus bas du sol nu "
        "(MNT) sous l'emprise. Agrandissez la carte et activez « Grille Lambert-93 » pour placer "
        "finement."
    )
    kinds = [*CATALOG, MESH_KEY]
    st.selectbox(
        "Type d'objet",
        kinds,
        key="obj_kind",
        format_func=lambda k: "Import glTF/GLB/OBJ" if k == MESH_KEY else CATALOG[k].label,
    )
    kind = ss.get("obj_kind", next(iter(CATALOG)))
    c1, c2, c3 = st.columns(3)
    if kind == MESH_KEY:
        st.file_uploader("Fichier 3D", type=["glb", "gltf", "obj"], key="obj_upload")
        st.number_input(
            "Hauteur cible (m, 0 = taille d'origine)", 0.0, 100.0, 0.0, key="obj_mesh_h"
        )
    else:
        tpl = CATALOG[kind]
        if tpl.radius:
            c1.number_input("Rayon (m)", 0.01, 50.0, tpl.radius, 0.05, key=f"obj_r_{kind}")
        else:
            c1.number_input("Largeur (m)", 0.1, 100.0, tpl.width, 0.1, key=f"obj_w_{kind}")
            c2.number_input("Profondeur (m)", 0.1, 100.0, tpl.depth, 0.1, key=f"obj_d_{kind}")
        c3.number_input("Hauteur (m)", 0.1, 100.0, tpl.height, 0.1, key=f"obj_h_{kind}")
    st.slider("Rotation (° horaire, nord L93)", 0, 359, 0, key="obj_rot")
    default_color = "#8B5A2B" if kind == MESH_KEY else CATALOG[kind].color
    st.color_picker("Couleur", default_color, key=f"obj_color_{kind}")
    ss.obj_color = ss.get(f"obj_color_{kind}", default_color)
    with st.expander("Saisie par coordonnées Lambert-93"):
        b = current_session().bbox
        cx, cy = b.center if b else (0.0, 0.0)
        x = st.number_input("x (m)", value=float(round(cx, 1)), key="obj_x", format="%.1f")
        y = st.number_input("y (m)", value=float(round(cy, 1)), key="obj_y", format="%.1f")
        if st.button("Ajouter cet objet", key="btn_add_obj"):
            add_object(x, y)
            st.rerun()


def placed_lists() -> None:
    s = current_session()
    if not (s.viewpoints or s.objects):
        return
    st.subheader("Éléments posés")
    for v in s.viewpoints:
        sec = (
            ", ".join(
                f"{k.az_start:g}–{k.az_end:g}°"
                + (" (saisi en nord vrai, converti L93)" if "nord vrai" in k.label else "")
                for k in v.sectors
            )
            or "tous azimuts"
        )
        a, b = st.columns([6, 1])
        a.write(f"**{v.id}** ({v.x:.0f}, {v.y:.0f}) œil {v.eye_height:g} m, secteur {sec}")
        b.button("✕", key=f"del_vp_{v.id}", on_click=cb_delete_viewpoint, args=(v.id,))
    for o in s.objects:
        a, b = st.columns([6, 1])
        z = ""
        if ss.scene is not None:
            try:
                z = f", pied {place_on_terrain(o, ss.scene.dtm).base_z:.1f} m NGF (MNT)"
            except ValueError:
                z = ", hors MNT"
        a.write(f"**{mapview.object_label(o)}**{z}")
        b.button("✕", key=f"del_obj_{o.id}", on_click=cb_delete_object, args=(o.id,))
    st.button("Tout effacer", key="btn_clear", on_click=cb_clear_items)


def file_bytes(path: Path) -> bytes:
    return path.read_bytes()


def download_buttons(prefix: str) -> None:
    """GLB, OBJ/GeoTIFF (zip), script Blender, metadata, scène+objets, rapport, session, tout."""
    gen: pl.GenerationResult | None = ss.gen
    ana = ss.ana
    files = {} if gen is None else gen.files
    cols = st.columns(3)
    i = 0

    def put(label: str, data: bytes | str, name: str, mime: str, key: str) -> None:
        nonlocal i
        cols[i % 3].download_button(
            label, data, file_name=name, mime=mime, key=f"{prefix}_{key}", on_click="ignore"
        )
        i += 1

    if "terrain.glb" in files:
        put(
            "Télécharger GLB",
            file_bytes(files["terrain.glb"]),
            "terrain.glb",
            "model/gltf-binary",
            "glb",
        )
        for key, names, label, fname in (
            ("obj", pl.OBJ_BUNDLE, "Télécharger OBJ (zip)", "terrain_obj.zip"),
            ("tif", pl.GEOTIFF_BUNDLE, "Télécharger GeoTIFF (zip)", "terrain_geotiff.zip"),
        ):
            ck = (ss.gen_key, key)
            if ck not in ss.zip_cache:
                ss.zip_cache[ck] = pl.zip_files(files, names)
            put(label, ss.zip_cache[ck], fname, "application/zip", key)
        if "import_blender.py" in files:
            script = file_bytes(files["import_blender.py"])
            put(
                "Télécharger import_blender.py",
                script,
                "import_blender.py",
                "text/x-python",
                "blender",
            )
    for name, label, mime in (
        ("metadata.json", "Télécharger metadata.json", "application/json"),
        ("scene_objets.glb", "Télécharger scene_objets.glb", "model/gltf-binary"),
    ):
        p = files.get(name)
        if p is not None and Path(p).is_file():
            put(label, file_bytes(Path(p)), name, mime, name.split(".")[0])
    if ana is not None:
        ids = [v.id for v in ana.viewpoints]
        vp = ss.get("result_vp") if ss.get("result_vp") in ids else (ids[0] if ids else None)
        frames = getattr(ana, "view_frames", {}).get(vp, [])
        vp_after = ana.files.get(f"vue_apres{frames[0].suffix}:{vp}") if frames else None
        if vp_after is not None and Path(vp_after).is_file():
            put(
                "Télécharger la vue (après)",
                file_bytes(Path(vp_after)),
                Path(vp_after).name,
                "image/png",
                "vue_apres",
            )
    out_dir = gen.out_dir if gen is not None else (ana.out_dir if ana is not None else None)
    if out_dir is not None and Path(out_dir).is_dir():
        ck_all = (ss.gen_key, "all", ss.ana_key)
        if ck_all not in ss.zip_cache:
            ss.zip_cache[ck_all] = pl.zip_output_dir(out_dir, only=pl.produced_paths(gen, ana))
        put(
            "Tout télécharger (zip)",
            ss.zip_cache[ck_all],
            "vueterrain_sortie.zip",
            "application/zip",
            "all",
        )
    if ana is not None and ana.report is not None and Path(ana.report).is_file():
        put(
            "Télécharger rapport.html",
            file_bytes(Path(ana.report)),
            "rapport.html",
            "text/html",
            "report",
        )
    session_json = json.dumps(current_session().to_dict(), indent=2, ensure_ascii=False)
    put("Télécharger session.json", session_json, "session.json", "application/json", "session")


def run_generation() -> None:
    s = Session.from_dict(current_session().to_dict())  # instantané
    s.output_dir = str(ss.out_dir)
    key = pl.session_digest(s, options().for_generation())
    if ss.gen is not None and ss.gen_key == key:
        st.info("Terrain déjà généré pour cette session : résultat réutilisé, aucun recalcul.")
        return
    bars = {name: st.progress(0.0, text=name) for name in pl.GENERATE_STEPS}

    def cb(step: str, frac: float) -> None:
        names = list(pl.GENERATE_STEPS)
        cur = names.index(step) if step in names else len(names) - 1
        for i, name in enumerate(names):
            lo, hi = pl.STEP_RANGES[name]
            local = (
                1.0
                if i < cur
                else (min(max((frac - lo) / (hi - lo), 0.0), 1.0) if i == cur else 0.0)
            )
            bars[name].progress(local, text=f"{name} : {local:.0%}")

    try:
        gen = pl.generate_terrain(s, ss.out_dir, cb, options=options())
    except pl.SurfaceLimitError as e:
        st.error(str(e))
        return
    except Exception as e:
        st.error(f"Échec de la génération : {type(e).__name__} : {e}")
        return
    ss.gen, ss.gen_key, ss.scene, ss.scene_key = gen, key, gen.scene, gen.key
    ss.zip_cache = {}
    invalidate_results()
    flash("success", "Terrain généré.")
    st.rerun()  # la carte (construite plus haut dans la page) doit refléter le nouvel état


def generate_panel() -> None:
    s = current_session()
    msg = bbox_message(s.bbox)
    disabled = s.bbox is None or bool(msg)
    if st.button("Générer le terrain", type="primary", disabled=disabled, key="btn_generate"):
        run_generation()
    if s.bbox is None:
        st.caption("Dessinez d'abord un rectangle sur la carte.")
    gen = ss.gen
    if gen is not None:
        fresh = ss.gen_key == pl.session_digest(s, options().for_generation())
        st.caption(
            f"Terrain dans `{gen.out_dir}`"
            + ("" if fresh else " (session modifiée depuis : « Générer » pour mettre à jour)")
        )
        st.download_button(
            "Télécharger GLB",
            file_bytes(gen.files["terrain.glb"]),
            file_name="terrain.glb",
            mime="model/gltf-binary",
            key="dl_glb_main",
            type="primary",
            on_click="ignore",
        )


def run_analysis_ui() -> None:
    s = Session.from_dict(current_session().to_dict())
    s.output_dir = str(ss.out_dir)
    hm = ss.get("heatmap_obj", "(aucune)")
    heatmap_for = None if hm in (None, "(aucune)") else hm
    key = pl.session_digest(s, options(), heatmap_for, bool(ss.get("adv_pano", False)))
    if ss.ana is not None and ss.ana_key == key:
        st.info("Résultats à jour pour cette session : aucun recalcul.")
        return
    bar = st.progress(0.0, text="analyse")

    def cb(step: str, frac: float) -> None:
        bar.progress(min(max(frac, 0.0), 1.0), text=f"{step} : {frac:.0%}")

    scene = ss.scene if ss.scene_key == pl.scene_key(s, options()) else None
    try:
        res = pl.analyze(
            s,
            scene,
            ss.out_dir,
            cb,
            heatmap_for=heatmap_for,
            options=options(),
            with_panoramax=bool(ss.get("adv_pano", False)),
        )
    except pl.SurfaceLimitError as e:
        st.error(str(e))
        return
    except Exception as e:
        st.error(f"Échec de l'analyse : {type(e).__name__} : {e}")
        return
    ss.ana, ss.ana_key, ss.ana_opts = res, key, options()
    flash("success", "Analyse terminée.")
    st.rerun()  # la heatmap doit apparaître sur la carte, construite avant ce panneau


def analysis_panel() -> None:
    s = current_session()
    st.subheader("Impact visuel")
    ids = [o.id for o in s.objects]
    if ss.get("heatmap_obj") not in ["(aucune)", *ids]:
        ss.heatmap_obj = "(aucune)"
    st.selectbox("Carte de chaleur pour l'objet", ["(aucune)", *ids], key="heatmap_obj")
    can = bool(s.viewpoints) and s.bbox is not None and not bbox_message(s.bbox)
    if st.button("Analyser l'impact visuel", disabled=not can, key="btn_analyze"):
        run_analysis_ui()
    if not s.viewpoints:
        st.caption("Posez au moins un point de vue (mode « Point de vue »).")
    if ss.ana is not None and ss.ana.heatmap is not None:
        st.checkbox("Afficher la heatmap sur la carte", value=True, key="show_heatmap")
        st.slider("Opacité de la heatmap", 0.0, 1.0, 0.6, 0.05, key="hm_opacity")
        st.caption(
            "Vert = peu gênant, rouge = très gênant ; marqueurs 1 à 5 = meilleures positions."
        )


def view_caption(fr: Any, opt: pl.PipelineOptions, relief: str) -> str:
    """Légende d'une vue : secteur réel (azimuts normalisés 0–360°), cadrage effectif
    (secteur ± marge), champ vertical et relief."""

    def deg(a: float) -> str:
        return f"{round(float(a) % 360.0) % 360:d}°"

    relief_txt = "sol nu (MNT)" if relief == "sol" else "avec arbres et bâti (MNS)"
    frame = (
        f"cadrage {deg(fr.az_start_deg)}–{deg(fr.az_start_deg + fr.az_span_deg)} "
        f"({fr.az_span_deg:.0f}° de large"
    )
    if fr.sector is not None:
        sect = f"secteur {deg(fr.sector.az_start)}–{deg(fr.sector.az_end)} (nord L93), "
        frame += f", secteur ± {opt.view_margin_deg:g}°)"
    else:
        sect = ""
        frame += ", nord L93)"
    return (
        f"{sect}{frame}, champ vertical {opt.view_el_min_deg:+.0f}° à "
        f"{opt.view_el_max_deg:+.0f}°, relief : {relief_txt}"
    )


def show_views(res: Any, vp: str, opt: pl.PipelineOptions | None = None) -> None:
    """Vue humaine (ADR 0011) du point de vue `vp` : avant puis après en pleine largeur."""
    frames = getattr(res, "view_frames", {}).get(vp, [])
    if not frames:
        return
    st.subheader("Vue depuis le point de vue")
    relief = getattr(res, "relief", "sol")
    opt = opt or options()
    for fr in frames:
        info = view_caption(fr, opt, relief)
        for kind, cap in (("avant", "Avant"), ("apres", "Après (avec objets)")):
            p = res.files.get(f"vue_{kind}{fr.suffix}:{vp}")
            if p is not None:
                st.image(str(p), caption=f"{cap} — {info}", width="stretch")
        p = res.files.get(f"vue_diff{fr.suffix}:{vp}")
        if p is not None:
            with st.expander("Différence (objets surlignés)"):
                st.image(str(p), caption=info, width="stretch")


def render_results() -> None:
    gen, res = ss.gen, ss.ana
    if gen is None and res is None:
        return
    st.header("Résultats")
    warns: list[str] = []
    if gen is not None:
        warns.extend(gen.warnings)
    if res is not None:
        warns.extend(w for w in [*res.warnings, *res.notes] if w not in warns)
    if warns:
        with st.expander(f"Avertissements ({len(warns)})", expanded=True):
            for w in warns:
                st.warning(w)
    if res is not None:
        ids = [v.id for v in res.viewpoints]
        vp = st.selectbox("Point de vue", ids, key="result_vp") if len(ids) > 1 else ids[0]
        show_views(res, vp, ss.get("ana_opts"))
        st.subheader("Métriques")
        st.dataframe(pl.metrics_rows(res), hide_index=True, width="stretch")
        for o in res.objects:
            st.caption(f"Score moyen pondéré de {o.id} : {res.weighted_score(o.id):.1f} / 100")
        if res.heatmap is not None:
            init = res.heatmap_initial_score
            if res.heatmap.best and init is not None:
                st.info("Carte de chaleur : " + pl.heatmap_summary(res.heatmap.best, init))
            hp = res.files.get(f"heatmap_png:{res.heatmap.object_id}")
            if hp is not None:
                with st.expander("Carte de chaleur (image)"):
                    st.image(str(hp), width="stretch")
    st.subheader("Téléchargements")
    download_buttons("res")


def handle_map_events(out: dict[str, Any] | None) -> None:
    """Rectangle dessiné et clics : chaque événement du composant n'est traité qu'une fois.

    Le composant renvoie à chaque exécution le dernier événement (obsolète après traitement) :
    on mémorise l'empreinte vue, **toujours** (même quand le mode courant ignore le clic, pour
    qu'un vieux clic ne soit pas rejoué au changement de mode). Les actions qui rendent un même
    clic légitime à nouveau (tout effacer, chargement) recréent le composant
    (`reset_map_events`), ce qui efface l'événement résiduel.
    """
    out = out or {}
    changed = False
    drawings = out.get("all_drawings")
    dsig = json.dumps(drawings, sort_keys=True) if drawings else None
    if dsig != ss.last_drawings_sig:
        ss.last_drawings_sig = dsig
        rect = mapview.drawn_bbox(drawings)
        if rect is not None and rect.cache_key() != ss.last_rect_sig:
            set_bbox(rect)
            changed = True
    click = out.get("last_clicked")
    csig = (round(float(click["lat"]), 7), round(float(click["lng"]), 7)) if click else None
    if csig != ss.last_click_sig:
        ss.last_click_sig = csig
        if csig is not None and ss.mode in (MODE_VP, MODE_OBJ):
            x, y = pl.point_to_l93(csig[1], csig[0], "EPSG:4326")
            (add_viewpoint if ss.mode == MODE_VP else add_object)(x, y)
            changed = True
    if changed:
        st.rerun()


def heatmap_overlay() -> pl.HeatmapOverlay | None:
    res = ss.ana
    if res is None or res.heatmap is None:
        return None
    if ss.hm_overlay_key != ss.ana_key:
        ss.hm_overlay, ss.hm_overlay_key = pl.heatmap_overlay_wgs84(res.heatmap.raster), ss.ana_key
    ov: pl.HeatmapOverlay = ss.hm_overlay
    return ov


# ---------------------------------------------------------------------------------------------
# Page
# ---------------------------------------------------------------------------------------------
def main() -> None:
    st.set_page_config(page_title="VueTerrain", page_icon="⛰️", layout="wide")
    init_state()
    process_upload()
    sidebar()
    st.title("VueTerrain")
    st.caption(
        "Terrain 3D texturé (LiDAR HD + ortho IGN) et impact visuel d'objets · "
        + " · ".join(mapview.FOOTER_ATTRIBUTIONS)
    )
    for kind, msg in ss.flash:
        getattr(st, kind)(msg)
    ss.flash = []

    s = current_session()
    left, right = st.columns([3, 2])
    bms = basemaps()
    lat, lon, zoom = ss.map_init
    with left:
        fmap = mapview.build_base_map(bms, (lat, lon), zoom, selected=ss.basemap)
        fg = mapview.build_overlays(
            s,
            bbox_ok=not bbox_message(s.bbox),
            result=ss.ana,
            show_heatmap=bool(ss.get("show_heatmap", True)),
            heatmap_opacity=float(ss.get("hm_opacity", 0.6)),
            heatmap_overlay=heatmap_overlay(),
            zone_tooltip=ss.get("mode") not in (MODE_VP, MODE_OBJ),
            ghost=ghost_object(),
        )
        out = st_folium(
            fmap,
            key=f"map_{ss.map_nonce}",
            height=600,
            use_container_width=True,
            returned_objects=["last_clicked", "all_drawings"],
            feature_group_to_add=fg,
        )
    with right:
        st.radio("Action au clic sur la carte", MODES, key="mode", horizontal=True)
        {MODE_ZONE: zone_panel, MODE_VP: viewpoint_panel, MODE_OBJ: object_panel}[ss.mode]()
        st.divider()
        generate_panel()
        placed_lists()
        st.divider()
        analysis_panel()
    handle_map_events(out)
    render_results()
    st.divider()
    st.caption(
        "Données et fonds de carte : "
        + " · ".join(mapview.FOOTER_ATTRIBUTIONS)
        + ". Outil gratuit, sans clé ni compte ; sources dans `data/sources.json`."
    )


if __name__ == "__main__":  # exécuté par Streamlit ; importable sans effet pour les tests
    main()
