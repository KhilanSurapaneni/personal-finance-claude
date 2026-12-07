"""Cleaning third-party text (CLAUDE.md §7.4), shared by the MCP server and dashboard.

Merchant descriptors and especially Venmo/PayPal memos and counterparty names
are written by strangers. Both readers strip control and invisible characters
and truncate them; the MCP server also puts them under ``untrusted_text``
(``mcp_server.untrusted``), and the dashboard shows them as plain text only.
"""

from __future__ import annotations

import unicodedata

MAX_LEN = 140
ELLIPSIS = "…"


def clean(value: str | None, max_len: int = MAX_LEN) -> str | None:
    """Strip control/format characters, collapse whitespace, truncate."""
    if value is None:
        return None
    # Category C* = control, format (incl. bidi overrides, zero-width), unassigned, private use.
    kept = "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in value)
    collapsed = " ".join(kept.split())
    if len(collapsed) > max_len:
        collapsed = collapsed[: max_len - 1].rstrip() + ELLIPSIS
    return collapsed or None
