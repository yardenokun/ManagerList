"""The built-in self-test (what the packaged EXE runs on a clean machine) passes from a clean interpreter."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_self_test_passes_in_a_fresh_process(tmp_path):
    report = tmp_path / "report.txt"
    done = subprocess.run(
        [sys.executable, str(ROOT / "main.py"), "--self-test", "--self-test-out", str(report)],
        capture_output=True, text=True, encoding="utf-8", timeout=180, check=False,
        env={**__import__("os").environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONUTF8": "1"},
    )
    text = report.read_text(encoding="utf-8")
    assert done.returncode == 0, text
    assert "RESULT: OK" in text and "FAIL" not in text
    for step in ("sqlite features", "bundled resources", "offline", "restore", "read-only"):
        assert any(step in line and line.startswith("PASS") for line in text.splitlines()), (step, text)
