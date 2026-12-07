"""get_profile, remember_fact, forget_fact, approve_fact, reword_fact (CLAUDE.md §8.2, §8.4).

Reads go through the read-only session. Writes go through
``ToolEnv.profile_writer`` (``db.session.make_profile_engine``), which can only
insert pending facts, approve them as Claude, supersede the older version and
mark facts rejected.

Claude may approve and reword facts, but only when
the owner asks in their own message. Each call must quote that request
(``owner_request``, kept in the audit log), and every fact Claude approves is
marked ``approved_by: claude`` wherever facts are shown.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from common.config import get_settings
from db import profile
from db.models import FACT_TOPICS, ProfileFact
from mcp_server.tools._common import (
    ToolEnv,
    ToolInputError,
    envelope,
    owner_request_text,
    parse_date,
    writer,
)

APPROVAL_NOTE = (
    "Saved as a proposal only. It is not used, and must not be treated as true, until it is "
    "approved. Show it to the owner and ask whether to approve it; if they say yes in their "
    "own message, call approve_fact. They can also run `uv run python -m sync.cli facts review`."
)


def _local_day(value: dt.datetime | None, env: ToolEnv) -> str | None:
    return None if value is None else value.astimezone(env.now().tzinfo).date().isoformat()


def _fact_row(f: ProfileFact, env: ToolEnv) -> dict[str, Any]:
    return {
        "id": f.id,
        "topic": f.topic,
        "subject": f.subject,
        "fact": f.fact,
        "confidence": f.confidence,
        "event_date": f.event_date.isoformat() if f.event_date else None,
        "approved_on": _local_day(f.decided_at, env),
        "approved_by": f.approved_by,
        "expires_on": _local_day(f.expires_at, env),
    }


def _pending_row(f: ProfileFact, env: ToolEnv) -> dict[str, Any]:
    return {
        "id": f.id,
        "topic": f.topic,
        "subject": f.subject,
        "fact": f.fact,
        "confidence": f.confidence,
        "event_date": f.event_date.isoformat() if f.event_date else None,
        "proposed_on": _local_day(f.created_at, env),
    }


def get_profile(env: ToolEnv, topic: str | None = None) -> dict[str, Any]:
    """Approved, unexpired facts, plus the proposals still awaiting approval (never true)."""
    if topic is not None and topic not in FACT_TOPICS:
        raise ToolInputError(f"topic must be one of {', '.join(FACT_TOPICS)}")
    now = env.now()
    with env.session_factory() as s:
        facts = profile.active_facts(s, now, topic)
        pending = [f for f in profile.pending_facts(s) if topic is None or f.topic == topic]
        return envelope(
            s,
            env,
            {
                "facts": [_fact_row(f, env) for f in facts],
                "pending_review": profile.pending_count(s),
                "pending_proposals": [_pending_row(f, env) for f in pending],
                "note": "Use only `facts` (approved). `pending_proposals` are NOT approved: "
                "never treat them as true or use them in answers. Approve one with "
                "approve_fact only if the owner asks in their own message. `approved_by: "
                "claude` marks facts you approved for the owner.",
            },
        )


def remember_fact(
    env: ToolEnv,
    topic: str,
    subject: str,
    fact: str,
    confidence: str,
    event_date: str | None = None,
    expires_on: str | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    """Propose a durable fact the owner stated. Always pending until they approve it."""
    event = parse_date(event_date, "event_date") if event_date else None
    expires = parse_date(expires_on, "expires_on") if expires_on else None
    with writer(env)() as s:
        try:
            result = profile.propose(
                s,
                topic=topic,
                subject=subject,
                fact=fact,
                confidence=confidence,
                now=env.now(),
                zone=get_settings().zone,
                event_date=event,
                expires_on=expires,
                source=source,
            )
        except profile.FactError as exc:
            raise ToolInputError(str(exc)) from None
        s.commit()
        row = result.fact
        return {
            "id": row.id,
            "status": "pending",
            "already_pending": not result.created,
            "topic": row.topic,
            "subject": row.subject,
            "fact": row.fact,
            "expires_on": _local_day(row.expires_at, env) or "180 days after approval",
            "note": APPROVAL_NOTE,
        }


def forget_fact(env: ToolEnv, fact_id: int) -> dict[str, Any]:
    """Reject a pending proposal or forget an approved fact (the owner asked)."""
    with writer(env)() as s:
        try:
            row = profile.reject(s, fact_id, env.now())
        except profile.FactError as exc:
            raise ToolInputError(str(exc)) from None
        s.commit()
        return {
            "id": row.id,
            "status": "rejected",
            "fact": row.fact,
            "note": "This fact is no longer used. The owner can add it back with "
            "`sync.cli facts add` if this was a mistake.",
        }


def approve_fact(
    env: ToolEnv, fact_id: int, owner_request: str, new_wording: str | None = None
) -> dict[str, Any]:
    """Approve a pending proposal (optionally reworded) because the owner asked."""
    request = owner_request_text(owner_request)
    with writer(env)() as s:
        try:
            replaced = profile.approve(s, fact_id, env.now(), new_text=new_wording, by="claude")
        except profile.FactError as exc:
            raise ToolInputError(str(exc)) from None
        row = s.get(ProfileFact, fact_id)
        if row is None:  # approve() just found it; only a concurrent delete could do this
            raise ToolInputError(f"no fact {fact_id}")
        s.commit()
        return {
            "id": row.id,
            "status": "active",
            "approved_by": "claude",
            "fact": row.fact,
            "expires_on": _local_day(row.expires_at, env),
            "replaced": [{"id": old.id, "fact": old.fact} for old in replaced],
            "owner_request": request,
            "note": "Approved at the owner's request and marked as approved by Claude. "
            "The owner can undo it with forget_fact or `sync.cli facts reject ID`.",
        }


def reword_fact(env: ToolEnv, fact_id: int, new_wording: str, owner_request: str) -> dict[str, Any]:
    """Change an approved fact's wording because the owner asked (old version kept)."""
    request = owner_request_text(owner_request)
    with writer(env)() as s:
        try:
            row = profile.reword(s, fact_id, new_wording, env.now(), by="claude")
        except profile.FactError as exc:
            raise ToolInputError(str(exc)) from None
        s.commit()
        return {
            "id": row.id,
            "replaces": fact_id,
            "status": "active",
            "approved_by": "claude",
            "fact": row.fact,
            "expires_on": _local_day(row.expires_at, env),
            "owner_request": request,
            "note": f"Fact #{fact_id} is replaced by #{row.id} (history kept), marked as "
            "approved by Claude. The owner can undo it with `sync.cli facts reject ID`.",
        }
