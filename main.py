"""ResearchManager entry point (dev: ``uv run python main.py``; build: PyInstaller ``ResearchManager.exe``)."""

import sys


def main() -> int:
    if "--self-test" in sys.argv:
        from researchmanager.selftest import run_selftest

        return run_selftest(sys.argv)
    from researchmanager.ui.app import run

    return run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
