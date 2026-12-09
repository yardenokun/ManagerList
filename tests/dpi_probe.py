"""Subprocess helper for test_ui_dpi.py: renders screens at a given Qt scale factor and reports clipping.

Run as:  python tests/dpi_probe.py <scale> <theme> <out_dir>
QT_SCALE_FACTOR must be set by the caller before the process starts (it is read at QApplication creation).
Prints one JSON document on stdout.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("RM_STRICT_I18N", "1")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))


def main() -> int:
    scale, theme_name, out_dir = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="rm-dpi-"))
    os.environ["LOCALAPPDATA"] = str(tmp / "appdata")
    os.environ["USERPROFILE"] = str(tmp / "home")
    (tmp / "appdata").mkdir()
    (tmp / "home").mkdir()

    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv[:1])
    from researchmanager import settings as st
    from researchmanager.core import workspace as ws
    from researchmanager.ui import theme
    from researchmanager.ui.app import AppController, configure_application

    import screens
    import uicheck

    configure_application(app)
    theme.apply_theme(app, theme_name)
    controller = AppController(app, st.Settings())
    controller.apply_theme()
    workspace = tmp / "מחלקת מחקר.rmdb"
    ws.create_workspace(workspace, "מחלקת מחקר — ניסויים", actor="בודק")
    env = screens.ScreenEnv(controller=controller, workspace=workspace, sessions=[])

    results = []
    sizes = {"min": None, "1366x768": (1366, 768)}
    for cls, factories in screens.SCREENS.items():
        for index, factory in enumerate(factories):
            for size_name, size in sizes.items():
                widget = factory(env)
                if size is None:
                    fixed = screens.MIN_SIZE.get(cls)
                    if fixed:
                        widget.resize(*fixed)
                    else:
                        widget.resize(widget.minimumSizeHint().expandedTo(widget.minimumSize()))
                else:
                    widget.resize(*size)
                widget.show()
                app.processEvents()
                clipped = uicheck.clipped_widgets(widget)
                shot = out_dir / f"{cls}-{index}-{size_name}-x{scale}-{theme_name}.png"
                widget.grab().save(str(shot))
                results.append({"screen": f"{cls}-{index}", "size": size_name, "clipped": clipped, "shot": shot.name})
                widget.close()
                widget.deleteLater()
                for session in env.sessions:
                    session.close()
                env.sessions.clear()
                app.processEvents()
    print("RESULT_JSON:" + json.dumps(results, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
