"""Profile facts (CLAUDE.md §8.4, §13.4).

Active facts are exactly what Claude's ``get_profile`` returns. Pending
proposals are listed too (Claude's tool only counts them) so the owner can see
what's waiting; they are clearly marked as not approved and are never used.
Approve and reject are dashboard actions (``api.actions``, Phase 5);
``sync.cli facts review`` still works on the Mac.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy.orm import Session

from common.text import clean
from db import profile
from db.models import ProfileFact

FACT_CHARS = 500
REVIEW_COMMAND = "uv run python -m sync.cli facts review"


def _day(value: dt.datetime | None, now: dt.datetime) -> str | None:
    return None if value is None else value.astimezone(now.tzinfo).date().isoformat()


def _fact(f: ProfileFact, now: dt.datetime) -> dict[str, Any]:
    return {
        "id": f.id,
        "topic": f.topic,
        "subject": f.subject,
        "fact": clean(f.fact, FACT_CHARS),
        "confidence": f.confidence,
        "proposed_by": f.proposed_by,
        "event_date": f.event_date.isoformat() if f.event_date else None,
        "proposed_on": _day(f.created_at, now),
        "approved_on": _day(f.decided_at, now),
        "approved_by": f.approved_by,
        "expires_on": _day(f.expires_at, now),
    }


def profile_payload(session: Session, now: dt.datetime) -> dict[str, Any]:
    """Approved, unexpired facts and the proposals waiting for review."""
    return {
        "active": [_fact(f, now) for f in profile.active_facts(session, now)],
        "pending": [_fact(f, now) for f in profile.pending_facts(session)],
        "review_command": REVIEW_COMMAND,
    }
