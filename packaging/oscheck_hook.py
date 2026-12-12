"""PyInstaller runtime hook: refuses, with a Hebrew box, to start on a Windows older than the bundled Qt.

It runs before main.py and so before any Qt DLL is loaded (the loader's own English "entry point not found"
box would come first otherwise). 16299 (Windows 10 version 1709) is the highest minimum Windows version of any
function that a bundled DLL imports (qwindows.dll imports uiautomationcore!UiaRaiseNotificationEvent
statically; measured on 2026-12-12 with the import tables of every .dll and .pyd in build/bundle_manifest.txt,
read with pefile, which PyInstaller installs; repeat that after a PySide6 upgrade). A threshold set too high
would lock out a PC that works, one set too low only leaves the loader's box, so the check uses 16299 and the
message names 1809, the version that the Qt 6.8 documentation states. Windows 7 and 32-bit Windows stop before
any code runs: only the README tells them."""

import sys

MIN_BUILD = 16299

if sys.getwindowsversion().platform_version[2] < MIN_BUILD:
    import ctypes  # not at the top: a start on a supported Windows pays for nothing but the comparison above

    text = "מנהל-יסט דורש Windows 10 גרסה 1809 ומעלה (או Windows 11).\nלבדיקת הגרסה: Windows+R, ואז winver."
    # MB_ICONERROR | MB_SETFOREGROUND (a process with no window must not hide behind the others) | MB_RIGHT |
    # MB_RTLREADING
    ctypes.windll.user32.MessageBoxW(None, text, "מנהל-יסט", 0x10 | 0x10000 | 0x80000 | 0x100000)
    sys.exit(1)
