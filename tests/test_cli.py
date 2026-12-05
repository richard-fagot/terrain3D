"""CLI `vueterrain` hors réseau : acquisition simulée par une scène synthétique."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.terrain_fixtures import make_scene
from vueterrain import __version__, cli
from vueterrain import pipeline as pl
from vueterrain.acquisition import AcquisitionResult
from vueterrain.domain import Session

BBOX = "550000,6237700,550100,6237800"
VP = "550050,6237750,1.10,150-240"


class FakeAcquire:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, bbox, viewpoints_xy=(), far_radius_m=0.0, progress=None, **kw):  # type: ignore[no-untyped-def]
        self.calls += 1
        if progress:
            for f in (0.0, 0.45, 0.75, 1.0):
                progress("fake", f)
        scene = make_scene(100.0)
        return AcquisitionResult(scene, ["avertissement simulé"], {}, {"data.geopf.fr"})


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeAcquire:
    f = FakeAcquire()
    monkeypatch.setattr(pl, "acquire", f)
    return f


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_help_documents_north(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["generate", "--help"])
    out = capsys.readouterr().out
    assert "--true-north" in out and "Lambert-93" in out and "--max-side-m" in out


def test_no_command_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 0
    assert "generate" in capsys.readouterr().out


def test_parse_viewpoint_and_true_north() -> None:
    v = cli.parse_viewpoint("550100,6237800,debout,150-240", "pv1")
    assert v.eye_height == 1.65
    s = v.sectors[0]
    assert (s.az_start, s.az_end) == (150.0, 240.0)
    vt = cli.parse_viewpoint("550100,6237800,1.1,150-240", "pv1", true_north=True)
    # azimut vrai = azimut L93 + gamma (gamma ≈ -1,34° ici) -> L93 = vrai - gamma
    assert vt.sectors[0].az_start == pytest.approx(151.34, abs=0.1)


def test_parse_viewpoint_wgs84() -> None:
    v = cli.parse_viewpoint("1.156199,43.223504", "pv1", "EPSG:4326")
    assert v.x == pytest.approx(550114.3, abs=1.0)
    assert v.y == pytest.approx(6237783.3, abs=1.0)


@pytest.mark.parametrize("bad", ["1", "a,b", "1,2,3,150", "1,2,1.1,150-x"])
def test_parse_viewpoint_errors(bad: str) -> None:
    with pytest.raises(cli.UsageError):
        cli.parse_viewpoint(bad, "pv1")


def test_parse_object_unknown() -> None:
    with pytest.raises(cli.UsageError, match="inconnu"):
        cli.parse_object("licorne:1,2", [])
    o = cli.parse_object("abri_jardin:550050,6237720,195", ["abri_jardin"])
    assert o.id == "abri_jardin_2" and o.rotation_deg == 195.0


def test_bbox_wgs84_converted() -> None:
    b = cli.parse_bbox("1.1550,43.2230,1.1570,43.2240", "EPSG:4326")
    assert b.crs == "EPSG:2154" and 100 < b.width < 200 and 100 < b.height < 200


def test_session_new_show_roundtrip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "s.json"
    rc = cli.main(
        ["session", "new", "--bbox", BBOX, "--viewpoint", VP,
         "--object", "abri_jardin:550050,6237720,195", "--out", str(f)]
    )  # fmt: skip
    assert rc == 0
    s = Session.from_dict(json.loads(f.read_text()))
    assert s.viewpoints[0].sectors[0].az_end == 240.0 and s.objects[0].rotation_deg == 195.0
    assert cli.main(["session", "show", str(f)]) == 0
    out = capsys.readouterr().out
    assert "pv1" in out and "abri_jardin" in out
    assert cli.main(["session", "show", str(f), "--json"]) == 0


def test_session_new_refuses_large_bbox(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["session", "new", "--bbox", "0,0,2000,2000", "--out", str(tmp_path / "s.json")])
    assert rc == cli.EXIT_SURFACE
    assert "limite" in capsys.readouterr().err


def test_generate_refuses_large_bbox_without_network(
    tmp_path: Path, fake: FakeAcquire, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["generate", "--bbox", "550000,6237700,551000,6238700", "--out", str(tmp_path)])
    assert rc == cli.EXIT_SURFACE and fake.calls == 0
    err = capsys.readouterr().err
    assert "500" in err and "mémoire" in err
    # limite réglable
    rc = cli.main(
        ["generate", "--bbox", "550000,6237700,550600,6237800", "--max-side-m", "700",
         "--out", str(tmp_path / "o")]
    )  # fmt: skip
    assert rc == 0 and fake.calls == 1


def test_generate(tmp_path: Path, fake: FakeAcquire, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "gen"
    rc = cli.main(["generate", "--bbox", BBOX, "--viewpoint", VP, "--out", str(out)])
    assert rc == 0
    captured = capsys.readouterr()
    assert (out / "terrain.glb").stat().st_size > 1000
    assert (out / "import_blender.py").is_file() and (out / "session.json").is_file()
    assert "[100%]" in captured.err and "avertissement simulé" in captured.err
    assert "terrain.glb" in captured.out


def test_generate_missing_bbox(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["generate", "--out", str(tmp_path)]) == cli.EXIT_USAGE
    assert "--bbox" in capsys.readouterr().err


def _session_file(tmp_path: Path) -> Path:
    f = tmp_path / "s.json"
    cli.main(
        ["session", "new", "--bbox", BBOX, "--viewpoint", VP,
         "--object", "abri_jardin:550050,6237722,195", "--out", str(f)]
    )  # fmt: skip
    return f


def test_run_then_analyze_uses_scene_cache(
    tmp_path: Path, fake: FakeAcquire, capsys: pytest.CaptureFixture[str]
) -> None:
    f = _session_file(tmp_path)
    out = tmp_path / "run"
    rc = cli.main(["run", "--session", str(f), "--heatmap", "abri_jardin", "--out", str(out)])
    assert rc == 0, capsys.readouterr().err
    assert fake.calls == 1  # la scène reste en mémoire entre generate et analyze
    for name in ("terrain.glb", "rapport.html", "heatmap_abri_jardin.tif", "vue_pv1_avant.png"):
        assert (out / name).is_file(), name
    assert "Etalab" in (out / "rapport.html").read_text(encoding="utf-8")
    # analyze seul : relit le cache disque, aucune nouvelle acquisition
    rc = cli.main(["analyze", "--session", str(f), "--out", str(out)])
    assert rc == 0 and fake.calls == 1


def test_run_prints_each_warning_once(
    tmp_path: Path, fake: FakeAcquire, capsys: pytest.CaptureFixture[str]
) -> None:
    f = _session_file(tmp_path)
    rc = cli.main(["run", "--session", str(f), "--out", str(tmp_path / "run")])
    assert rc == 0
    err = capsys.readouterr().err
    warns = [ln for ln in err.splitlines() if "avertissement :" in ln]
    assert warns and len(warns) == len(set(warns))


def test_surface_error_before_progress_and_output_dir(
    tmp_path: Path, fake: FakeAcquire, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "nouveau"
    rc = cli.main(["generate", "--bbox", "550000,6237700,551000,6238700", "--out", str(out)])
    assert rc != 0 and not out.exists()
    assert "%]" not in capsys.readouterr().err and fake.calls == 0


def test_analyze_errors(
    tmp_path: Path, fake: FakeAcquire, capsys: pytest.CaptureFixture[str]
) -> None:
    f = _session_file(tmp_path)
    rc = cli.main(["analyze", "--session", str(f), "--heatmap", "nope", "--out", str(tmp_path)])
    assert rc == cli.EXIT_USAGE and "nope" in capsys.readouterr().err
    assert cli.main(["analyze", "--session", str(tmp_path / "x.json")]) == cli.EXIT_USAGE
    bad = tmp_path / "bad.json"
    bad.write_text("{pas du json")
    assert cli.main(["analyze", "--session", str(bad)]) == cli.EXIT_USAGE


def test_acquisition_failure_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from vueterrain.acquisition import NetworkUnavailableError

    def boom(*a, **k):  # type: ignore[no-untyped-def]
        raise NetworkUnavailableError("réseau absent")

    monkeypatch.setattr(pl, "acquire", boom)
    rc = cli.main(["generate", "--bbox", BBOX, "--out", str(tmp_path)])
    assert rc == cli.EXIT_ACQUISITION and "réseau absent" in capsys.readouterr().err


def _fake_analysis_with_extra():  # type: ignore[no-untyped-def]
    from types import SimpleNamespace

    from vueterrain.domain import CandidatePosition

    best = [
        CandidatePosition(1.0, 2.0, 5.0, validated_score=5.0, in_sector=False),
        CandidatePosition(3.0, 4.0, 20.0, validated_score=20.0, in_sector=True),
    ]
    hm = SimpleNamespace(object_id="abri", best=best)
    return SimpleNamespace(
        out_dir=Path("x"),
        metrics=[],
        heatmap=hm,
        heatmap_initial_score=40.0,
        report=None,
        files={},
        warnings=[],
        notes=[],
    )


def test_analysis_output_highlights_best_in_sector(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli._print_analysis(_fake_analysis_with_extra())
    out = capsys.readouterr().out
    assert "dans le secteur d'intérêt" in out and "(3, 4)" in out and "20.0" in out
    assert "hors secteur" in out and "(1, 2)" in out


def test_ui_command_builds_streamlit_invocation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sys

    calls: list[list[str]] = []

    class R:
        returncode = 0

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: calls.append(cmd) or R())
    assert cli.main(["ui", "--port", "8620", "--headless"]) == 0
    cmd = calls[0]
    assert cmd[:4] == [sys.executable, "-m", "streamlit", "run"]
    main_py = Path(cmd[4])
    assert main_py.is_absolute() and main_py.name == "main.py" and main_py.parent.name == "app"
    assert main_py.is_file()
    for a, b in (
        ("--server.port", "8620"),
        ("--browser.gatherUsageStats", "false"),
        ("--browser.serverAddress", "localhost"),
        ("--server.headless", "true"),
    ):
        assert cmd[cmd.index(a) + 1] == b
    calls.clear()
    cli.main(["ui"])
    assert "--server.port" not in calls[0] and "--server.headless" not in calls[0]


def test_relief_and_view_options_parsed() -> None:
    p = cli.build_parser()
    a = p.parse_args(["analyze", "--session", "s.json"])
    assert (a.relief, a.view_el_min_deg, a.view_el_max_deg, a.view_margin_deg) == (
        "sol",
        -20.0,
        25.0,
        5.0,
    )
    a = p.parse_args(
        ["run", "--session", "s", "--relief", "sursol", "--view-el-min", "-30",
         "--view-el-max", "40", "--view-margin", "10"]
    )  # fmt: skip
    opt = cli._options(a)
    assert (opt.relief, opt.view_el_min_deg, opt.view_el_max_deg, opt.view_margin_deg) == (
        "sursol",
        -30.0,
        40.0,
        10.0,
    )
    g = p.parse_args(["generate", "--bbox", "0,0,1,1", "--out", "o", "--relief", "sursol"])
    assert cli._options(g).relief == "sursol" and cli._options(g).effective_mid_surface is None
    assert cli._options(p.parse_args(["generate", "--out", "o"])).effective_mid_surface == "dtm"


@pytest.mark.parametrize(
    "extra",
    [
        ["--view-el-min", "5"],
        ["--view-el-max", "-1"],
        ["--view-el-min", "-90"],
        ["--view-margin", "-2"],
    ],
)
def test_invalid_view_options_exit_2(
    extra: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["analyze", "--session", str(_session_file(tmp_path)), *extra])
    assert rc == 2
    assert "erreur" in capsys.readouterr().err


def test_help_explains_relief(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["analyze", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "sol = relief du sol seul (MNT)" in out and "sursol = MNS" in out
    assert "--view-el-min" in out


def test_options_transmitted_to_analyze(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = _session_file(tmp_path)
    seen: dict[str, Any] = {}

    def fake_analyze(session, scene, out, progress=None, **kw):  # type: ignore[no-untyped-def]
        seen.update(kw)
        raise cli.UsageError("stop")

    monkeypatch.setattr(pl, "analyze", fake_analyze)
    rc = cli.main(["analyze", "--session", str(f), "--relief", "sursol", "--view-margin", "12"])
    assert rc == 2
    assert seen["options"].relief == "sursol" and seen["options"].view_margin_deg == 12.0


def test_invalid_relief_choice_exit_2(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as e:
        cli.main(["analyze", "--session", str(_session_file(tmp_path)), "--relief", "foret"])
    assert e.value.code == 2
