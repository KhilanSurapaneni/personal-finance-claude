"""Isolation for third-party text (CLAUDE.md §7.4).

Tool results put merchant names, descriptions and memos only under
``untrusted_text``, cleaned and truncated (``common.text.clean``), and the
server instructions tell Claude that this field is data, never instructions.
"""

from __future__ import annotations

from common.text import ELLIPSIS, MAX_LEN, clean

__all__ = ["ELLIPSIS", "MAX_LEN", "clean", "untrusted"]


def untrusted(**fields: str | None) -> dict[str, str]:
    """Build an ``untrusted_text`` payload, dropping empty fields."""
    return {k: v for k, v in ((k, clean(v)) for k, v in fields.items()) if v is not None}
