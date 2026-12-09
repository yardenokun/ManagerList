"""Clipping checks at 100/125/150% scale (and light/dark), each in a fresh process because the scale factor is
fixed when QApplication is created. Screenshots go to tests/artifacts/ for manual review."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "tests" / "artifacts" / "screens"


def probe(scale: str, theme: str) -> list[dict]:
    env = dict(os.environ, QT_SCALE_FACTOR=scale, QT_ENABLE_HIGHDPI_SCALING="1", PYTHONUTF8="1")
    done = subprocess.run(
        [sys.executable, str(ROOT / "tests" / "dpi_probe.py"), scale, theme, str(ARTIFACTS)],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=300, check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    line = next(ln for ln in done.stdout.splitlines() if ln.startswith("RESULT_JSON:"))
    return json.loads(line[len("RESULT_JSON:"):])


@pytest.mark.parametrize(("scale", "theme"), [("1", "light"), ("1.25", "light"), ("1.5", "light"), ("1.25", "dark")])
def test_no_clipped_text_at_scale(scale, theme):
    results = probe(scale, theme)
    assert len(results) >= 20, "probe did not cover the screen registry"
    bad = {f"{r['screen']}@{r['size']}": r["clipped"] for r in results if r["clipped"]}
    assert not bad, bad
