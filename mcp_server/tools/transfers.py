"""Transfer review from Claude (Phase 5, chunk 35).

``transfer_review_queue`` (read) lists what the matcher isn't sure of, from the
same shared query as the dashboard and ``sync.cli transfers review``.
``decide_transfer`` (only when the owner asks, quoting them as
``owner_request``) records a decision through Claude's guarded connection and
asks the ``sync`` daemon to re-run the rules, which happens within a minute.
Claude can't change the owner's own decisions.
"""

from __future__ import annotations

from typing import Any

from db import transfer_decisions as decide
from db.queries import transfers as queue_q
from mcp_server.tools._common import (
    ToolEnv,
    ToolInputError,
    envelope,
    owner_request_text,
    usd,
    writer,
)
from mcp_server.untrusted import untrusted

MAX_LIMIT = 100
ACTIONS = ("confirm", "not_transfer", "pair", "undo")
HOW = {
    "one_sided": "confirm (link_id) if it really moved between the owner's own accounts, "
    "or not_transfer (txn_ids) to count it as spending or income",
    "unconfirmed": "confirm (link_id), or not_transfer (both txn_ids)",
    "possible_pair": "pair (txn_ids: out, then in) if the owner says it's one transfer, "
    "or not_transfer (both txn_ids) to stop showing it",
}


def _side(side: queue_q.Side) -> dict[str, Any]:
    row: dict[str, Any] = {
        "txn_id": side.txn_id,
        "date": side.date.isoformat(),
        "direction": "in" if side.amount_cents < 0 else "out",
        "amount_usd": usd(abs(side.amount_cents)),
        "account": str(side.account) if side.account else None,
    }
    if side.text:
        row["untrusted_text"] = untrusted(description=side.text)
    return row


def _item(item: queue_q.ReviewItem) -> dict[str, Any]:
    row: dict[str, Any] = {
        "kind": item.kind,
        "date": item.date.isoformat(),
        "explanation": item.explanation,
        "out": _side(item.out),
        "in": _side(item.in_) if item.in_ else None,
        "how_to_decide": HOW[item.kind],
    }
    if item.link_id is not None:
        row["link_id"] = item.link_id
    return row


def transfer_review_queue(env: ToolEnv, limit: int = 20) -> dict[str, Any]:
    """Uncertain transfers and look-alike pairs, newest first."""
    if not 1 <= limit <= MAX_LIMIT:
        raise ToolInputError(f"limit must be between 1 and {MAX_LIMIT}")
    with env.session_factory() as s:
        q = queue_q.review_queue(s, env.today, limit)
        return envelope(
            s,
            env,
            {
                "total": q.total,
                "counts": q.counts,
                "items": [_item(i) for i in q.items],
                "note": "Show these to the owner and let them decide. Only call "
                "decide_transfer when the owner, in their own message, says what one is.",
            },
        )


def decide_transfer(
    env: ToolEnv,
    action: str,
    owner_request: str,
    link_id: int | None = None,
    txn_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Record the owner's decision about a transfer; the rules apply it within a minute."""
    request = owner_request_text(owner_request)
    if action not in ACTIONS:
        raise ToolInputError(f"action must be one of {', '.join(ACTIONS)}")
    ids = list(txn_ids or [])
    now = env.now()
    with writer(env)() as s:
        try:
            if action == "confirm":
                if link_id is None:
                    raise ToolInputError("confirm needs link_id")
                done = decide.confirm(s, link_id, "claude", now)
            elif action == "not_transfer":
                done = decide.not_transfer(s, ids, "claude", now)
            elif action == "pair":
                if len(ids) != 2:
                    raise ToolInputError("pair needs txn_ids: [money out, money in]")
                done = decide.pair(s, ids[0], ids[1], "claude", now)
            else:
                if len(ids) != 1:
                    raise ToolInputError("undo needs one txn_id")
                done = decide.undo(s, ids[0], "claude")
        except decide.DecisionError as exc:
            raise ToolInputError(str(exc)) from None
        decide.request_rules(s, "claude", now)
        s.commit()
    return {
        "action": done.action,
        "txn_ids": done.txn_ids,
        "link_id": done.link_id,
        "owner_request": request,
        "decided_by": "claude",
        "note": "Saved. The ledger rules re-run within a minute (while the sync job is "
        "running), then spending, income and transfers reflect it; later syncs keep it. "
        "To take it back: decide_transfer(action='undo', txn_ids=[one of these]).",
    }
