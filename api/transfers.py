"""The transfer review queue for the dashboard (Phase 5, chunk 38).

Same shared query as Claude's ``transfer_review_queue`` and ``sync.cli transfers
review``. Descriptions are third-party text: cleaned and shown as plain text.
``rules_pending`` says a decision is waiting for the ``sync`` daemon's next
rules run (within a minute), so the screen can say spending hasn't caught up.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from db.models import RulesRequest
from db.queries import transfers as queue_q

DEFAULT_LIMIT = 50
MAX_LIMIT = 500


def _side(side: queue_q.Side) -> dict[str, Any]:
    return queue_q.side_dict(side)  # text is already cleaned and truncated


def review_payload(session: Session, today: dt.date, limit: int) -> dict[str, Any]:
    """Uncertain transfers and look-alike pairs, newest first."""
    q = queue_q.review_queue(session, today, limit)
    waiting = session.scalar(
        select(func.count()).select_from(RulesRequest).where(RulesRequest.done_at.is_(None))
    )
    return {
        "total": q.total,
        "counts": q.counts,
        "items": [
            {
                "kind": i.kind,
                "date": i.date.isoformat(),
                "explanation": i.explanation,
                "link_id": i.link_id,
                "out": _side(i.out),
                "in": _side(i.in_) if i.in_ else None,
            }
            for i in q.items
        ],
        "rules_pending": bool(waiting),
        "undo_command": "uv run python -m sync.cli transfers undo TXN_ID",
    }
