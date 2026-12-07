"""Audit log of every MCP tool call (CLAUDE.md §2 Phase 2, §5).

Each call records: tool, arguments, rows returned, duration, caller and
whether it succeeded. Rows go through ``db.session.make_audit_engine``, a
connection that can only INSERT into ``audit_log``; SQLite triggers also
refuse UPDATE/DELETE on it.

Results themselves are never stored (they're financial data), only their size.
Arguments are what Claude sent (dates, search text, ids); they're capped at
2,000 characters.

The caller comes from ``current_caller``: ``stdio`` by default, and
``http:<email>`` when the HTTP guard has verified a Cloudflare Access sign-in.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from contextvars import ContextVar
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from db.models import AuditLog

log = logging.getLogger(__name__)

current_caller: ContextVar[str] = ContextVar("current_caller", default="stdio")
MAX_ARGS_CHARS = 2000
MAX_ERROR_CHARS = 200
# List fields that count as the result's "rows" (data_quality notes don't).
ROW_FIELDS = (
    "transactions",
    "accounts",
    "months",
    "series",
    "charges",
    "categories",
    "facts",
    "items",
    "events",
    "positions",
)


def row_count(result: Any) -> int | None:
    """How many rows a tool result carried, or None for a single summary."""
    if not isinstance(result, dict):
        return None
    lists = [len(result[k]) for k in ROW_FIELDS if isinstance(result.get(k), list)]
    return sum(lists) if lists else None


def args_json(args: dict[str, Any]) -> str:
    """Arguments Claude actually set (no nulls) as compact JSON, capped in size."""
    given = {k: v for k, v in args.items() if v is not None}
    text = json.dumps(given, sort_keys=True, default=str, separators=(",", ":"))
    return text if len(text) <= MAX_ARGS_CHARS else text[: MAX_ARGS_CHARS - 1] + "…"


class AuditSink:
    """Writes ``audit_log`` rows through an append-only session factory."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._sessions = session_factory

    def record(
        self,
        *,
        tool: str,
        args: dict[str, Any],
        rows: int | None,
        duration_ms: int,
        error: str | None = None,
    ) -> None:
        """Append one row. A failure to audit is logged, never raised to Claude."""
        entry = AuditLog(
            ts=dt.datetime.now(dt.UTC),
            tool=tool,
            args_json=args_json(args),
            row_count=rows,
            duration_ms=duration_ms,
            caller=current_caller.get()[:200],
            outcome="error" if error else "ok",
            error=error[:MAX_ERROR_CHARS] if error else None,
        )
        try:
            with self._sessions() as session:
                session.add(entry)
                session.commit()
        except SQLAlchemyError as exc:
            log.error("Could not write audit_log row for %s: %s", tool, type(exc).__name__)
