"""Application errors with stable codes that map to Hebrew messages.

English ``detail`` text is for the optional "technical details" panel and the log only.
"""

from __future__ import annotations

from researchmanager.i18n import ltr, t

_LTR_PARAMS = frozenset({"drive", "path", "uid", "name_ltr"})


class RMError(Exception):
    """Base error. ``code`` is a stable i18n key suffix: ``error.<code>``."""

    code = "unexpected"

    def __init__(self, code: str | None = None, *, detail: str = "", **params: object) -> None:
        if code is not None:
            self.code = code
        self.params = params
        self.detail = detail
        super().__init__(f"{self.code}: {detail}" if detail else self.code)

    def user_message(self) -> str:
        key = f"error.{self.code}"
        # Technical tokens (drive letters, paths, ids) are Latin: isolate them so they render LTR inside Hebrew text.
        params = {k: (ltr(v) if k in _LTR_PARAMS and isinstance(v, str) else v) for k, v in self.params.items()}
        try:
            return t(key, **params)
        except KeyError:
            return t("error.unexpected")


class WorkspaceError(RMError):
    """A workspace could not be created/opened/validated."""


class ReadOnlyWorkspace(RMError):
    code = "read_only"


class Cancelled(RMError):
    code = "cancelled"


class ValidationError(RMError):
    code = "invalid"
