"""CLI `vueterrain` : generate, analyze, run, ui, session new|show.

Tout passe par `vueterrain.pipeline` (même orchestration que l'application Streamlit).
Progression sur stderr, résultats (chemins) sur stdout.

Codes de retour : 0 succès ; 1 erreur d'exécution ; 2 arguments ou fichier de session
invalides ; 3 zone au-delà de la limite de surface ; 4 échec d'acquisition (réseau, données).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from vueterrain import __version__
from vueterrain import pipeline as pl
from vueterrain.domain import (
    DEFAULT_CRS,
    EYE_HEIGHT_SEATED,
    EYE_HEIGHT_STANDING,
    Bbox,
    Session,
    Viewpoint,
)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_SURFACE = 3
EXIT_ACQUISITION = 4

AZIMUTH_HELP = (
    "Azimuts : degrés depuis le nord, sens horaire. Par défaut ils sont exprimés dans le nord "
    "du quadrillage Lambert-93 (axe +Y d'EPSG:2154, convention interne, ADR 0001) ; avec "
    "--true-north ils sont saisis en nord vrai (géographique) et convertis en nord L93 au "
    "point de vue (azimut vrai = azimut L93 + convergence des méridiens, ≈ -1,3° dans le "
    "Sud-Ouest)."
)


class UsageError(ValueError):
    """Argument de ligne de commande invalide."""


# ---------------------------------------------------------------------------------------------
# Analyse des options
# ---------------------------------------------------------------------------------------------
def _floats(text: str, what: str, n_min: int, n_max: int) -> list[float]:
    parts = [p.strip() for p in text.split(",")]
    if not n_min <= len(parts) <= n_max:
        raise UsageError(f"{what} : {n_min} à {n_max} valeurs séparées par des virgules attendues")
    try:
        return [float(p) for p in parts]
    except ValueError:
        raise UsageError(f"{what} : valeurs numériques attendues, reçu « {text} »") from None


def parse_bbox(text: str, crs: str = DEFAULT_CRS) -> Bbox:
    xmin, ymin, xmax, ymax = _floats(text, "--bbox xmin,ymin,xmax,ymax", 4, 4)
    if not (xmax > xmin and ymax > ymin):
        raise UsageError("--bbox : il faut xmin < xmax et ymin < ymax")
    return pl.bbox_to_l93(xmin, ymin, xmax, ymax, crs)


def parse_viewpoint(
    text: str,
    vp_id: str,
    crs: str = DEFAULT_CRS,
    true_north: bool = False,
) -> Viewpoint:
    """`x,y[,eye_h[,az0-az1]]` ; eye_h en mètres ou `assis` (1,10) / `debout` (1,65)."""
    parts = [p.strip() for p in text.split(",")]
    if not 2 <= len(parts) <= 4:
        raise UsageError(f"--viewpoint « {text} » : format x,y[,hauteur_œil[,az0-az1]]")
    try:
        x, y = float(parts[0]), float(parts[1])
        eye = EYE_HEIGHT_SEATED
        if len(parts) >= 3:
            presets = {"assis": EYE_HEIGHT_SEATED, "debout": EYE_HEIGHT_STANDING}
            eye = presets[parts[2]] if parts[2] in presets else float(parts[2])
        sector = None
        if len(parts) == 4:
            a0, sep, a1 = parts[3].partition("-")
            if not sep:
                raise UsageError(f"--viewpoint « {text} » : secteur au format az0-az1")
            sector = (float(a0), float(a1))
    except ValueError:
        raise UsageError(f"--viewpoint « {text} » : valeurs numériques attendues") from None
    if eye <= 0:
        raise UsageError("--viewpoint : la hauteur d'œil doit être > 0")
    x, y = pl.point_to_l93(x, y, crs)
    return pl.make_viewpoint(vp_id, x, y, eye, sector, true_north=true_north)


def parse_object(text: str, existing_ids: Sequence[str], crs: str = DEFAULT_CRS) -> Any:
    """`type:x,y[,rot]` avec `type` ∈ CATALOG ; rot = rotation horaire en degrés."""
    from vueterrain.objects import CATALOG, make_object

    kind, sep, rest = text.partition(":")
    if not sep:
        raise UsageError(f"--object « {text} » : format type:x,y[,rotation]")
    if kind not in CATALOG:
        raise UsageError(f"--object : type « {kind} » inconnu ; disponibles : {sorted(CATALOG)}")
    vals = _floats(rest, f"--object {text}", 2, 3)
    x, y = pl.point_to_l93(vals[0], vals[1], crs)
    rot = vals[2] if len(vals) == 3 else 0.0
    return make_object(kind, x, y, id=pl.unique_id(kind, existing_ids), rotation_deg=rot)


def build_session(args: argparse.Namespace) -> Session:
    """Session depuis `--session` (optionnel) complétée par --bbox/--viewpoint/--object."""
    session = Session()
    if getattr(args, "session", None):
        session = _read_session(args.session)
    crs = getattr(args, "crs", DEFAULT_CRS)
    if getattr(args, "bbox", None):
        session.bbox = parse_bbox(args.bbox, crs)
    for text in getattr(args, "viewpoint", None) or []:
        vp_id = pl.unique_id(f"pv{len(session.viewpoints) + 1}", [v.id for v in session.viewpoints])
        session.viewpoints.append(
            parse_viewpoint(text, vp_id, crs, getattr(args, "true_north", False))
        )
    for text in getattr(args, "object", None) or []:
        session.objects.append(parse_object(text, [o.id for o in session.objects], crs))
    return session


def _read_session(path: str) -> Session:
    try:
        return pl.load_session(path)
    except FileNotFoundError:
        raise UsageError(f"fichier de session introuvable : {path}") from None
    except ValueError as e:
        raise UsageError(str(e)) from None


# ---------------------------------------------------------------------------------------------
# Progression
# ---------------------------------------------------------------------------------------------
def make_progress(stream: Any = None) -> Callable[[str, float], None]:
    """Affiche `[ 45%] étape` sur stderr (une ligne par changement d'étape ou +10 %)."""
    last: list[Any] = ["", -100]  # [étape, pourcentage]

    def cb(step: str, frac: float) -> None:
        pct = round(100 * frac)
        if (step != last[0] or pct - last[1] >= 10 or pct >= 100) and (
            step != last[0] or pct != last[1]
        ):
            print(f"[{pct:3d}%] {step}", file=stream or sys.stderr, flush=True)
            last[0], last[1] = step, pct

    return cb


def _options(args: argparse.Namespace) -> pl.PipelineOptions:
    """Options de pipeline ; valeurs invalides (relief, champ vertical, marge) -> UsageError."""
    kw: dict[str, Any] = {}
    for name in ("relief", "view_el_min_deg", "view_el_max_deg", "view_margin_deg"):
        if hasattr(args, name):
            kw[name] = getattr(args, name)
    try:
        return pl.PipelineOptions(
            max_side_m=args.max_side_m,
            far_radius_m=args.far_radius_m,
            far_resolution_m=args.far_resolution_m,
            with_ortho=not args.no_ortho,
            **kw,
        )
    except ValueError as e:
        raise UsageError(str(e)) from None


# ---------------------------------------------------------------------------------------------
# Sous-commandes
# ---------------------------------------------------------------------------------------------
def _print_generation(gen: pl.GenerationResult) -> list[str]:
    """Affiche le résultat ; retourne les avertissements affichés (pour éviter les doublons)."""
    print(f"Terrain généré dans {gen.out_dir} ({'scène en cache' if gen.from_cache else 'acquis'})")
    for name, p in sorted(gen.files.items()):
        print(f"  {name}: {p}")
    for w in gen.warnings:
        print(f"  avertissement : {w}", file=sys.stderr)
    return list(gen.warnings)


def _print_analysis(res: Any, already: Sequence[str] = ()) -> None:
    print(f"Analyse dans {res.out_dir}")
    for m in res.metrics:
        print(
            f"  {m.object_id} @ {m.viewpoint_id} : score {m.score:.1f}, visible={m.visible}, "
            f"{m.solid_angle_sr:.4f} sr, paysage masqué {100 * m.landscape_masked_frac:.0f} %"
        )
    if res.heatmap is not None and res.heatmap.best:
        print(
            f"  heatmap {res.heatmap.object_id} : "
            + pl.heatmap_summary(res.heatmap.best, res.heatmap_initial_score)
        )
    if res.report:
        print(f"  rapport : {res.report}")
    for key, p in sorted(res.files.items()):
        print(f"  {key}: {p}")
    for w in dict.fromkeys([*res.warnings, *res.notes]):
        if w not in already:
            print(f"  avertissement : {w}", file=sys.stderr)


def cmd_ui(args: argparse.Namespace) -> int:
    """Lance l'interface Streamlit depuis n'importe quel répertoire.

    Les options sont passées en ligne de commande car `.streamlit/config.toml` n'est lu que
    depuis la racine du dépôt (télémétrie désactivée, ADR 0009).
    """
    main_py = Path(__file__).resolve().parent / "app" / "main.py"
    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(main_py),
        "--browser.gatherUsageStats",
        "false",
        "--browser.serverAddress",
        "localhost",
    ]
    if args.port is not None:
        cmd += ["--server.port", str(args.port)]
    if args.headless:
        cmd += ["--server.headless", "true"]
    try:
        return int(subprocess.run(cmd, check=False).returncode)
    except KeyboardInterrupt:
        return 0


def cmd_generate(args: argparse.Namespace) -> int:
    session = build_session(args)
    if session.bbox is None:
        raise UsageError("--bbox (ou --session avec une zone) est requis")
    gen = pl.generate_terrain(session, args.out, make_progress(), options=_options(args))
    _print_generation(gen)
    return EXIT_OK


def cmd_analyze(args: argparse.Namespace) -> int:
    session = _read_session(args.session)
    out = args.out or session.output_dir
    res = pl.analyze(
        session,
        None,
        out,
        make_progress(),
        heatmap_for=args.heatmap,
        with_panoramax=args.panoramax,
        options=_options(args),
    )
    _print_analysis(res)
    return EXIT_OK


def cmd_run(args: argparse.Namespace) -> int:
    session = _read_session(args.session)
    out = args.out or session.output_dir
    gen, res = pl.run_all(
        session,
        out,
        make_progress(),
        heatmap_for=args.heatmap,
        with_panoramax=args.panoramax,
        options=_options(args),
    )
    shown = _print_generation(gen)
    _print_analysis(res, shown)
    return EXIT_OK


def cmd_session_new(args: argparse.Namespace) -> int:
    session = build_session(args)
    if args.output_dir:
        session.output_dir = args.output_dir
    if session.bbox is not None:
        pl.check_surface(session.bbox, args.max_side_m)
    p = pl.save_session(session, args.out)
    print(f"Session écrite : {p} ({pl.session_summary(session)})")
    return EXIT_OK


def cmd_session_show(args: argparse.Namespace) -> int:
    session = _read_session(args.file)
    if args.json:
        print(json.dumps(session.to_dict(), indent=2, ensure_ascii=False))
        return EXIT_OK
    print(f"Session {args.file} : {pl.session_summary(session)}")
    b = session.bbox
    if b is not None:
        print(f"  zone : {b.xmin:.1f},{b.ymin:.1f},{b.xmax:.1f},{b.ymax:.1f} ({b.crs})")
        msg = pl.surface_limit_message(b, args.max_side_m)
        if msg:
            print(f"  ATTENTION : {msg}")
    for v in session.viewpoints:
        secs = ", ".join(f"{s.az_start:g}–{s.az_end:g}° (L93)" for s in v.sectors) or "tous azimuts"
        print(f"  point de vue {v.id} : ({v.x:.1f}, {v.y:.1f}) œil {v.eye_height:g} m ; {secs}")
    for o in session.objects:
        dims = f"R{o.radius:g}" if o.radius else f"{o.width:g}×{o.depth:g}"
        print(
            f"  objet {o.id} : {o.shape.value} {dims}×{o.height:g} m en ({o.x:.1f}, {o.y:.1f}), "
            f"rotation {o.rotation_deg:g}°"
        )
    print(f"  dossier de sortie : {session.output_dir}")
    return EXIT_OK


# ---------------------------------------------------------------------------------------------
# Parseur
# ---------------------------------------------------------------------------------------------
def _add_limits(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("limites et acquisition")
    g.add_argument(
        "--max-side-m",
        type=float,
        default=pl.DEFAULT_MAX_SIDE_M,
        metavar="M",
        help="côté maximal de la zone en mètres (défaut %(default)g : volume LiDAR, temps de "
        "maillage et mémoire croissent avec la surface)",
    )
    g.add_argument(
        "--far-radius-m",
        type=float,
        default=pl.DEFAULT_FAR_RADIUS_M,
        metavar="M",
        help="portée du relief lointain (défaut %(default)g m)",
    )
    g.add_argument(
        "--far-resolution-m", type=float, default=None, metavar="M", help="pas du relief lointain"
    )
    g.add_argument("--no-ortho", action="store_true", help="ne pas télécharger l'orthophoto")


RELIEF_HELP = (
    "relief : sol = relief du sol seul (MNT), arbres et bâti ignorés pour la vue et le score ; "
    "sursol = MNS (arbres et bâti inclus). Défaut : sol"
)


def _add_relief(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("relief")
    g.add_argument(
        "--relief",
        choices=["sol", "sursol"],
        default=pl.DEFAULT_RELIEF,
        help=RELIEF_HELP,
    )


def _add_view(p: argparse.ArgumentParser) -> None:
    _add_relief(p)
    g = p.add_argument_group("vue humaine du secteur")
    g.add_argument(
        "--view-el-min",
        dest="view_el_min_deg",
        type=float,
        default=pl.DEFAULT_VIEW_EL_MIN_DEG,
        metavar="DEG",
        help="bas du champ vertical de la vue, < 0, ≥ -60 (défaut %(default)g)",
    )
    g.add_argument(
        "--view-el-max",
        dest="view_el_max_deg",
        type=float,
        default=pl.DEFAULT_VIEW_EL_MAX_DEG,
        metavar="DEG",
        help="haut du champ vertical de la vue, > 0, ≤ 60 (défaut %(default)g)",
    )
    g.add_argument(
        "--view-margin",
        dest="view_margin_deg",
        type=float,
        default=pl.DEFAULT_VIEW_MARGIN_DEG,
        metavar="DEG",
        help="marge latérale autour du secteur, ≥ 0 (défaut %(default)g)",
    )


def _add_scene_inputs(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("zone, points de vue et objets")
    g.add_argument("--session", metavar="FICHIER", help="session JSON de départ")
    g.add_argument("--bbox", metavar="xmin,ymin,xmax,ymax", help="zone à modéliser")
    g.add_argument(
        "--crs",
        default=DEFAULT_CRS,
        choices=[DEFAULT_CRS, "EPSG:4326"],
        help="CRS des coordonnées de --bbox, --viewpoint et --object (défaut %(default)s ; "
        "EPSG:4326 = longitude,latitude)",
    )
    g.add_argument(
        "--viewpoint",
        action="append",
        metavar="x,y[,œil[,az0-az1]]",
        help="point de vue (répétable) ; œil en m (défaut 1.10, ou assis/debout) ; secteur "
        "d'intérêt az0-az1 en sens horaire. " + AZIMUTH_HELP,
    )
    g.add_argument(
        "--true-north",
        action="store_true",
        help="azimuts des secteurs saisis en nord vrai (converti en nord L93)",
    )
    g.add_argument(
        "--object",
        action="append",
        metavar="type:x,y[,rot]",
        help="objet du catalogue (répétable) : abri_jardin, cabane, poteau, portique_jeux, "
        "garage, pergola ; rot = rotation horaire en degrés",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vueterrain",
        description="Terrain 3D texturé (IGN LiDAR HD + ortho) et analyse d'impact visuel. "
        "Données : © IGN – Licence Ouverte Etalab 2.0 ; © contributeurs OpenStreetMap ; "
        "Panoramax – CC-BY-SA 4.0 ; Copernicus DEM © DLR/Airbus.",
        epilog=AZIMUTH_HELP + " Codes de retour : 0 ok, 1 erreur, 2 arguments invalides, "
        "3 zone trop grande, 4 échec d'acquisition.",
    )
    parser.add_argument("--version", action="version", version=f"vueterrain {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="commande")

    g = sub.add_parser("generate", help="télécharger et générer le terrain 3D (GLB, OBJ, GeoTIFF)")
    _add_scene_inputs(g)
    _add_limits(g)
    g.add_argument("--out", required=True, metavar="DIR", help="dossier de sortie")
    _add_relief(g)
    g.set_defaults(func=cmd_generate)

    a = sub.add_parser("analyze", help="analyser l'impact visuel des objets d'une session")
    a.add_argument("--session", required=True, metavar="FICHIER", help="session JSON")
    a.add_argument("--heatmap", metavar="OBJ_ID", help="carte de chaleur pour cet objet")
    a.add_argument("--out", metavar="DIR", help="dossier de sortie (défaut : output_dir)")
    a.add_argument("--panoramax", action="store_true", help="contrôle par photo 360° Panoramax")
    _add_limits(a)
    _add_view(a)
    a.set_defaults(func=cmd_analyze)

    r = sub.add_parser("run", help="tout enchaîner : terrain, exports, analyse, rapport")
    r.add_argument("--session", required=True, metavar="FICHIER", help="session JSON")
    r.add_argument("--heatmap", metavar="OBJ_ID", help="carte de chaleur pour cet objet")
    r.add_argument("--out", metavar="DIR", help="dossier de sortie (défaut : output_dir)")
    r.add_argument("--panoramax", action="store_true", help="contrôle par photo 360° Panoramax")
    _add_limits(r)
    _add_view(r)
    r.set_defaults(func=cmd_run)

    u = sub.add_parser("ui", help="lancer l'interface Streamlit (sans télémétrie)")
    u.add_argument("--port", type=int, default=None, metavar="N", help="port du serveur")
    u.add_argument("--headless", action="store_true", help="ne pas ouvrir le navigateur")
    u.set_defaults(func=cmd_ui)

    s = sub.add_parser("session", help="créer ou afficher une session JSON")
    ssub = s.add_subparsers(dest="session_command", metavar="action", required=True)
    sn = ssub.add_parser("new", help="créer un fichier de session")
    _add_scene_inputs(sn)
    sn.add_argument("--out", required=True, metavar="FICHIER", help="session.json à écrire")
    sn.add_argument("--output-dir", metavar="DIR", help="dossier de sortie à consigner")
    sn.add_argument("--max-side-m", type=float, default=pl.DEFAULT_MAX_SIDE_M, metavar="M")
    sn.set_defaults(func=cmd_session_new)
    ss = ssub.add_parser("show", help="résumer une session")
    ss.add_argument("file", metavar="FICHIER")
    ss.add_argument("--json", action="store_true", help="afficher le JSON brut")
    ss.add_argument("--max-side-m", type=float, default=pl.DEFAULT_MAX_SIDE_M, metavar="M")
    ss.set_defaults(func=cmd_session_show)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return EXIT_OK
    try:
        return int(func(args))
    except UsageError as e:
        print(f"vueterrain: erreur : {e}", file=sys.stderr)
        return EXIT_USAGE
    except pl.SurfaceLimitError as e:
        print(f"vueterrain: zone refusée : {e}", file=sys.stderr)
        return EXIT_SURFACE
    except KeyboardInterrupt:
        print("vueterrain: interrompu", file=sys.stderr)
        return 130
    except Exception as e:
        from vueterrain.acquisition import AcquisitionError

        if isinstance(e, AcquisitionError):
            print(f"vueterrain: échec d'acquisition : {e}", file=sys.stderr)
            return EXIT_ACQUISITION
        if isinstance(e, ValueError):
            print(f"vueterrain: erreur : {e}", file=sys.stderr)
            return EXIT_USAGE
        print(f"vueterrain: erreur inattendue : {type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
