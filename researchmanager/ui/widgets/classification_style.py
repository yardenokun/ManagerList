"""Text and style helpers shared by the classification tabs and editors (no widgets of their own).

* ``literal_html`` - user-chosen names go into texts that Qt may render as rich text (message boxes, tooltips and
  labels guess the format from the first line, so a category called ``<i>x</i>`` would lose its tags). The helper
  returns rich text in which every character shows literally; use it wherever such a name meets a Qt text setter
  whose format cannot be set to plain text.
* ``button_css`` / ``checkbox_css`` - the compact toolbar buttons and the 28 px check boxes of the page, with a
  keyboard focus ring that is visible on every one of them (the theme's primary button has an accent border that
  swallows its own focus ring).
"""

from __future__ import annotations

import html

from researchmanager.ui.theme import Theme

CONTROL_HEIGHT = 28  # the UI rule: interactive controls are at least this high


def literal_html(text: str) -> str:
    """*text* as rich text that displays every character exactly as written (markup, ``&`` and line breaks)."""
    return "<p>" + html.escape(text, quote=False).replace("\n", "<br>") + "</p>"


def button_css(th: Theme, *, primary: bool) -> str:
    """A toolbar push button: tighter side padding than the theme (five buttons must fit the 960 px window) and a
    focus ring that is visible also on the accent-filled primary button (it uses the text colour there)."""
    ring = th.text if primary else th.accent
    return (
        "QPushButton { padding: 8px 12px; }"
        f"QPushButton:focus {{ border: 2px solid {ring}; padding: 7px 11px; }}"
    )


def checkbox_css(th: Theme) -> str:
    """A check box with a comfortable hit target and a frame around it while it has the keyboard focus."""
    return (
        f"QCheckBox {{ min-height: {CONTROL_HEIGHT}px; padding: 0 4px; border: 2px solid transparent;"
        " border-radius: 6px; }"
        f"QCheckBox:focus {{ border: 2px solid {th.accent}; }}"
    )


def arrow_button_css(th: Theme) -> str:
    """The icon-only up/down buttons: a boxed look, so enabled and disabled arrows differ at a glance."""
    return (
        f"QToolButton {{ background: {th.surface}; border: 1px solid {th.border}; border-radius: 8px; }}"
        f"QToolButton:hover {{ background: {th.surface_alt}; }}"
        f"QToolButton:focus {{ border: 2px solid {th.accent}; }}"
        f"QToolButton:disabled {{ background: {th.bg}; border: 1px solid {th.border}; }}"
    )
