"""The dashboard's actions (Phase 5, chunk 37): the owner's own decisions.

Approve or reject a profile fact, and decide a transfer from the review queue.
Each runs on the dashboard's narrow writer (``db.session.make_dashboard_engine``)
and writes its ``audit_log`` row (caller ``dashboard``) in the same
transaction, so an action and its record land together or not at all.
No action calls Plaid or imports ``sync``: transfer decisions add a
``rules_requests`` row and the ``sync`` daemon re-runs the rules within a minute.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from typing import Any

from sqlalchemy.orm import Session

from db import profile
from db import transfer_decisions as decide
from db.models import AuditLog

CALLER = "dashboard"
TRANSFER_ACTIONS = ("confirm", "not_transfer", "pair", "undo")


class ActionError(ValueError):
    """An action that can't be done; the message is safe to show."""


def _audit(session: Session, tool: str, args: dict[str, Any], started: float) -> None:
    session.add(
        AuditLog(
            ts=dt.datetime.now(dt.UTC),
            tool=f"dashboard:{tool}",
            args_json=json.dumps(args, sort_keys=True, default=str)[:2000],
            row_count=1,
            duration_ms=int((time.monotonic() - started) * 1000),
            caller=CALLER,
            outcome="ok",
            error=None,
        )
    )


def fact_status(session: Session, fact_id: int, action: str, now: dt.datetime) -> dict[str, Any]:
    """Approve (as the owner) or reject a fact. Commits."""
    started = time.monotonic()
    try:
        if action == "approve":
            superseded = profile.approve(session, fact_id, now, by="owner")
            result: dict[str, Any] = {
                "id": fact_id,
                "status": "active",
                "superseded": [f.id for f in superseded],
            }
        elif action == "reject":
            profile.reject(session, fact_id, now)
            result = {"id": fact_id, "status": "rejected"}
        else:
            raise ActionError("action must be approve or reject")
    except profile.FactError as exc:
        raise ActionError(str(exc)) from None
    _audit(session, f"{action}_fact", {"fact_id": fact_id}, started)
    session.commit()
    return result


def _ids(body: dict[str, Any]) -> list[int]:
    raw = body.get("txn_ids") or []
    if not isinstance(raw, list) or len(raw) > 2 or not all(type(i) is int for i in raw):
        raise ActionError("txn_ids must be a list of up to two transaction ids")
    return raw


def transfer(session: Session, body: dict[str, Any], now: dt.datetime) -> dict[str, Any]:
    """Record the owner's transfer decision and ask for a rules run. Commits."""
    started = time.monotonic()
    action = body.get("action")
    if action not in TRANSFER_ACTIONS:
        raise ActionError(f"action must be one of {', '.join(TRANSFER_ACTIONS)}")
    ids = _ids(body)
    link_id = body.get("link_id")
    try:
        if action == "confirm":
            if type(link_id) is not int:
                raise ActionError("confirm needs link_id")
            done = decide.confirm(session, link_id, "owner", now)
        elif action == "not_transfer":
            done = decide.not_transfer(session, ids, "owner", now)
        elif action == "pair":
            if len(ids) != 2:
                raise ActionError("pair needs txn_ids: [money out, money in]")
            done = decide.pair(session, ids[0], ids[1], "owner", now)
        else:
            if len(ids) != 1:
                raise ActionError("undo needs one transaction id")
            done = decide.undo(session, ids[0], "owner")
    except decide.DecisionError as exc:
        raise ActionError(str(exc)) from None
    decide.request_rules(session, "owner", now)
    _audit(
        session,
        "decide_transfer",
        {"action": action, "link_id": link_id, "txn_ids": ids},
        started,
    )
    session.commit()
    return {
        "action": done.action,
        "txn_ids": done.txn_ids,
        "link_id": done.link_id,
        "applies": "within a minute, when the sync job re-runs the rules",
    }
