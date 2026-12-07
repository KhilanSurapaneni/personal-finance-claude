"""Profile facts lifecycle (CLAUDE.md §8.4), shared by the MCP tools and the CLI.

    pending --approve--> active --(newer active fact, same topic+subject)--> superseded
       |                   |--(expires_at passes)--> expired (computed, not stored)
       '--reject-----------'--reject/forget--> rejected

Claude reaches ``propose``, ``reject``, ``approve`` and ``reword`` through
``db.session.make_profile_engine`` (which can't do anything else).
Claude may approve or reword facts, but only when the
owner asks in chat; every fact it approves has ``approved_by = 'claude'`` so the
owner can spot and undo it. Renewing and adding facts directly stay owner-only
(``sync.cli facts``).

Expiry defaults: a planned expense expires 7 days after its date; anything
else 180 days after it's approved, unless renewed.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from db.models import CONFIDENCES, FACT_APPROVERS, FACT_TOPICS, ProfileFact

DEFAULT_LIFETIME = dt.timedelta(days=180)
PLANNED_GRACE = dt.timedelta(days=7)
MAX_FACT_CHARS = 500
MAX_SOURCE_CHARS = 200
MAX_PENDING = 30  # stop a runaway (or manipulated) conversation from flooding the queue
SUBJECT = re.compile(r"^[a-z0-9][a-z0-9_]{0,39}$")


class FactError(ValueError):
    """Invalid fact input or an operation the fact's state doesn't allow."""


@dataclass(frozen=True)
class Proposed:
    """Result of ``propose``."""

    fact: ProfileFact
    created: bool  # False = an identical pending fact already existed


def clean_text(value: str | None, limit: int) -> str:
    """Drop control/format characters (incl. bidi/zero-width), collapse whitespace."""
    text = "".join(ch for ch in (value or "") if not unicodedata.category(ch).startswith("C"))
    return " ".join(text.split())[:limit]


def normalize_subject(value: str) -> str:
    subject = re.sub(r"[\s\-]+", "_", (value or "").strip().lower())
    if not SUBJECT.match(subject):
        raise FactError(
            "subject must be a short key like 'rent', 'paycheck' or 'safety_floor' "
            "(letters, digits, underscores; up to 40)"
        )
    return subject


def _end_of_day(day: dt.date, zone: ZoneInfo) -> dt.datetime:
    """Start of the following day in the owner's zone, as UTC."""
    return dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), zone).astimezone(dt.UTC)


def validate(
    *,
    topic: str,
    subject: str,
    fact: str,
    confidence: str,
    event_date: dt.date | None,
    expires_on: dt.date | None,
    today: dt.date,
) -> tuple[str, str]:
    """Check inputs; return (normalized subject, cleaned fact text)."""
    if topic not in FACT_TOPICS:
        raise FactError(f"topic must be one of {', '.join(FACT_TOPICS)}")
    if confidence not in CONFIDENCES:
        raise FactError(f"confidence must be one of {', '.join(CONFIDENCES)}")
    text = clean_text(fact, MAX_FACT_CHARS + 1)
    if not text:
        raise FactError("fact is empty")
    if len(text) > MAX_FACT_CHARS:
        raise FactError(f"fact is longer than {MAX_FACT_CHARS} characters")
    if topic == "planned_expenses" and event_date is None:
        raise FactError("planned_expenses need event_date (when the expense happens)")
    if expires_on is not None and expires_on <= today:
        raise FactError("expires_on must be in the future")
    return normalize_subject(subject), text


def expiry_for(
    topic: str, event_date: dt.date | None, expires_on: dt.date | None, zone: ZoneInfo
) -> dt.datetime | None:
    """Explicit expiry, or the planned-expense default. None = set on approval (180 days)."""
    if expires_on is not None:
        return _end_of_day(expires_on, zone)
    if topic == "planned_expenses" and event_date is not None:
        return _end_of_day(event_date + PLANNED_GRACE, zone)
    return None


def pending_count(session: Session) -> int:
    return (
        session.scalar(select(func.count(ProfileFact.id)).where(ProfileFact.status == "pending"))
        or 0
    )


def pending_facts(session: Session) -> list[ProfileFact]:
    """Proposals waiting for the owner's review, oldest first (never used until approved)."""
    return list(
        session.scalars(
            select(ProfileFact)
            .where(ProfileFact.status == "pending")
            .order_by(ProfileFact.created_at, ProfileFact.id)
        )
    )


def propose(
    session: Session,
    *,
    topic: str,
    subject: str,
    fact: str,
    confidence: str,
    now: dt.datetime,
    zone: ZoneInfo,
    event_date: dt.date | None = None,
    expires_on: dt.date | None = None,
    source: str | None = None,
    proposed_by: str = "claude",
) -> Proposed:
    """Create a pending fact (Claude) — never active. The caller commits."""
    today = now.astimezone(zone).date()
    subject, text = validate(
        topic=topic,
        subject=subject,
        fact=fact,
        confidence=confidence,
        event_date=event_date,
        expires_on=expires_on,
        today=today,
    )
    same = session.scalar(
        select(ProfileFact).where(
            ProfileFact.status == "pending",
            ProfileFact.topic == topic,
            ProfileFact.subject == subject,
            ProfileFact.fact == text,
        )
    )
    if same is not None:
        return Proposed(same, created=False)
    if pending_count(session) >= MAX_PENDING:
        raise FactError(
            f"{MAX_PENDING} facts are already waiting for the owner's review; "
            "ask them to run `sync.cli facts review` first"
        )
    row = ProfileFact(
        topic=topic,
        subject=subject,
        fact=text,
        confidence=confidence,
        event_date=event_date,
        expires_at=expiry_for(topic, event_date, expires_on, zone),
        source_conversation=clean_text(source, MAX_SOURCE_CHARS) or None,
        proposed_by=proposed_by,
        status="pending",
    )
    session.add(row)
    session.flush()
    return Proposed(row, created=True)


def approved_label(fact: ProfileFact) -> str:
    """How a fact in use came to be approved, for every place that shows its inputs."""
    return "approved by Claude at your request" if fact.approved_by == "claude" else "approved"


def is_expired(fact: ProfileFact, now: dt.datetime) -> bool:
    return fact.expires_at is not None and fact.expires_at <= now


def active_facts(session: Session, now: dt.datetime, topic: str | None = None) -> list[ProfileFact]:
    """Approved, unexpired facts — the only ones Claude or a forecast may use."""
    query = select(ProfileFact).where(ProfileFact.status == "active")
    if topic is not None:
        query = query.where(ProfileFact.topic == topic)
    rows = session.scalars(query.order_by(ProfileFact.topic, ProfileFact.subject)).all()
    return [f for f in rows if not is_expired(f, now)]


def reject(session: Session, fact_id: int, now: dt.datetime) -> ProfileFact:
    """Reject a pending fact or forget an active one. The caller commits."""
    fact = session.get(ProfileFact, fact_id)
    if fact is None:
        raise FactError(f"no fact {fact_id}")
    if fact.status not in ("pending", "active"):
        raise FactError(f"fact {fact_id} is already {fact.status}")
    fact.status = "rejected"
    fact.decided_at = now
    session.flush()
    return fact


def _new_wording(new_text: str) -> str:
    text = clean_text(new_text, MAX_FACT_CHARS + 1)
    if not text or len(text) > MAX_FACT_CHARS:
        raise FactError(f"the new wording must be 1-{MAX_FACT_CHARS} characters")
    return text


def approve(
    session: Session,
    fact_id: int,
    now: dt.datetime,
    *,
    new_text: str | None = None,
    by: str = "owner",
) -> list[ProfileFact]:
    """Activate a pending fact (optionally reworded); supersede same topic+subject.

    ``by`` is who approved it: the owner (CLI) or Claude (only when the owner
    asked in chat). Returns the facts it superseded. The caller commits.
    """
    if by not in FACT_APPROVERS:
        raise FactError(f"approved by must be one of {', '.join(FACT_APPROVERS)}")
    fact = session.get(ProfileFact, fact_id)
    if fact is None:
        raise FactError(f"no fact {fact_id}")
    if fact.status != "pending":
        raise FactError(f"fact {fact_id} is {fact.status}, not pending")
    text = _new_wording(new_text) if new_text is not None else fact.fact
    expires_at = fact.expires_at or now + DEFAULT_LIFETIME
    if expires_at <= now:
        raise FactError(f"fact {fact_id} would already be expired; reject it instead")
    # Look up what it replaces before changing the fact, so nothing is flushed in
    # between (Claude's connection refuses a half-approved row).
    older = session.scalars(
        select(ProfileFact).where(
            ProfileFact.status == "active",
            ProfileFact.topic == fact.topic,
            ProfileFact.subject == fact.subject,
            ProfileFact.id != fact.id,
        )
    ).all()
    fact.fact = text
    fact.expires_at = expires_at
    for old in older:
        old.status = "superseded"
        old.superseded_by = fact.id
        old.decided_at = now
    fact.status = "active"
    fact.decided_at = now
    fact.approved_by = by
    session.flush()
    return list(older)


def reword(
    session: Session, fact_id: int, new_text: str, now: dt.datetime, *, by: str = "owner"
) -> ProfileFact:
    """Replace an approved fact's wording; the old version is kept as superseded.

    The new fact keeps the old one's topic, subject, confidence, date and
    expiry (rewording never extends a fact's life). The caller commits.
    """
    old = session.get(ProfileFact, fact_id)
    if old is None:
        raise FactError(f"no fact {fact_id}")
    if old.status != "active" or is_expired(old, now):
        raise FactError(f"fact {fact_id} is not an approved, unexpired fact")
    text = _new_wording(new_text)
    if text == old.fact:
        raise FactError("the new wording is the same as the current one")
    row = ProfileFact(
        topic=old.topic,
        subject=old.subject,
        fact=text,
        confidence=old.confidence,
        event_date=old.event_date,
        expires_at=old.expires_at,
        source_conversation=f"reworded from fact #{old.id}",
        proposed_by="claude" if by == "claude" else "owner",
        status="pending",
    )
    session.add(row)
    session.flush()
    approve(session, row.id, now, by=by)
    return row


# --- owner-only (CLI) -----------------------------------------------------------------


def add_owner_fact(
    session: Session,
    *,
    topic: str,
    subject: str,
    fact: str,
    now: dt.datetime,
    zone: ZoneInfo,
    event_date: dt.date | None = None,
    expires_on: dt.date | None = None,
) -> ProfileFact:
    """A fact the owner states directly: active at once (supersedes as usual)."""
    proposed = propose(
        session,
        topic=topic,
        subject=subject,
        fact=fact,
        confidence="high",
        now=now,
        zone=zone,
        event_date=event_date,
        expires_on=expires_on,
        source="added by the owner (CLI)",
        proposed_by="owner",
    )
    approve(session, proposed.fact.id, now)
    return proposed.fact


def renew(
    session: Session, fact_id: int, now: dt.datetime, days: int = DEFAULT_LIFETIME.days
) -> ProfileFact:
    """Push an active (or recently expired) fact's expiry to ``days`` from now."""
    fact = session.get(ProfileFact, fact_id)
    if fact is None:
        raise FactError(f"no fact {fact_id}")
    if fact.status != "active":
        raise FactError(f"fact {fact_id} is {fact.status}; only approved facts can be renewed")
    if days < 1:
        raise FactError("days must be at least 1")
    fact.expires_at = now + dt.timedelta(days=days)
    session.flush()
    return fact
