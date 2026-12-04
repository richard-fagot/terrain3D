"""`vueterrain run` sur la zone test (réseau) : `uv run pytest -m network tests/test_cli_network.py`."""

from __future__ import annotations

from pathlib import Path

import pytest

from vueterrain import cli

pytestmark = pytest.mark.network

ROOT = Path(__file__).resolve().parents[1]
SESSION = ROOT / "examples" / "session_zone_test.json"
OUT = ROOT / "out" / "zone_test_cli"


def test_run_zone_test() -> None:
    rc = cli.main(["run", "--session", str(SESSION), "--heatmap", "abri", "--out", str(OUT)])
    assert rc == 0
    assert (OUT / "terrain.glb").stat().st_size > 100_000
    assert (OUT / "rapport.html").is_file() and (OUT / "heatmap_abri.tif").is_file()
    assert (OUT / "heatmap_abri.png").is_file() and (OUT / "horizon_terrasse.csv").is_file()
    text = (OUT / "rapport.html").read_text(encoding="utf-8")
    assert "Etalab 2.0" in text
