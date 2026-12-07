"""Obligation edits from Claude (Phase 5, chunk 33): only when the owner asks.

Each tool takes ``owner_request``, the owner's own words asking for the change
(kept in the audit log with the call), and writes through Claude's guarded
connection (``db.session.make_profile_engine``), which can only make
owner-marked edits to ``obligations``. The edits themselves are the same
functions the CLI uses (``db.obligations_edit``), so detection after each sync
keeps them, exactly as it keeps the owner's CLI edits.
"""

from __future__ import annotations

from typing import Any

from db import obligations_edit as edit
from db import schedule
from db.models import Obligation
from db.queries.obligations import KIND_LABEL
from mcp_server.tools._common import (
    ToolEnv,
    ToolInputError,
    owner_request_text,
    parse_date,
    to_cents,
    usd,
    writer,
)

UNDO = {
    "amount": "set_obligation with back_to_detected=true (for detected ones), or a new amount",
    "off": "resume_obligation",
    "on": "pause_obligation",
}


def _describe(ob: Obligation) -> dict[str, Any]:
    rule = schedule.parse(ob.rrule) if ob.rrule else None
    row: dict[str, Any] = {
        "obligation_id": ob.id,
        "type": KIND_LABEL[ob.kind],
        "label": ob.label,
        "direction": "in" if ob.amount_cents < 0 else "out",
        "amount_usd": usd(abs(ob.amount_cents)),
        "amount_set_by_owner": ob.amount_basis == "owner",
        "repeats": schedule.describe(rule, ob.last_seen) if rule else "once",
        "status": ob.status,
    }
    if ob.due_date and not rule:
        row["date"] = ob.due_date.isoformat()
    return row


def _done(ob: Obligation, request: str, note: str) -> dict[str, Any]:
    return {
        "obligation": _describe(ob),
        "owner_request": request,
        "note": note + " Saved as the owner's change: detection after each sync keeps it. "
        "upcoming_obligations and forecast_cash use it right away.",
    }


def _rule(day_of_month: int | None, every_weeks: int | None = None) -> schedule.Rule | None:
    try:
        return edit.rule_from(day_of_month, every_weeks)
    except edit.ObligationError as exc:
        raise ToolInputError(str(exc)) from None


def set_obligation(
    env: ToolEnv,
    obligation_id: int,
    owner_request: str,
    amount_usd: float | None = None,
    day_of_month: int | None = None,
    label: str | None = None,
    back_to_detected: bool = False,
) -> dict[str, Any]:
    """Correct an obligation's amount, monthly day or name (owner-marked)."""
    request = owner_request_text(owner_request)
    cents = to_cents(amount_usd, "amount_usd")
    rule = _rule(day_of_month)
    with writer(env)() as s:
        try:
            ob = edit.update(
                s,
                obligation_id,
                amount_cents=cents,
                rule=rule,
                label=label,
                auto=back_to_detected,
            ).obligation
        except edit.ObligationError as exc:
            raise ToolInputError(str(exc)) from None
        s.commit()
        note = (
            "Back to detected values; the amount and day refresh at the next sync."
            if back_to_detected
            else "Updated."
        )
        return _done(ob, request, note)


def add_obligation(
    env: ToolEnv,
    kind: str,
    label: str,
    amount_usd: float,
    owner_request: str,
    date: str | None = None,
    day_of_month: int | None = None,
    every_weeks: int | None = None,
    account_id: int | None = None,
) -> dict[str, Any]:
    """Add rent, tuition, a bill or income the owner described."""
    request = owner_request_text(owner_request)
    cents = to_cents(amount_usd, "amount_usd") or 0
    first = parse_date(date, "date") if date else None
    rule = _rule(day_of_month, every_weeks)
    with writer(env)() as s:
        try:
            ob = edit.add(
                s, kind, label, cents, first=first, rule=rule, account_id=account_id
            ).obligation
        except edit.ObligationError as exc:
            raise ToolInputError(str(exc)) from None
        s.commit()
        return _done(ob, request, f"Added. To undo: pause_obligation({ob.id}).")


def set_status(env: ToolEnv, obligation_id: int, owner_request: str, *, on: bool) -> dict[str, Any]:
    """Count an obligation again, or stop counting it."""
    request = owner_request_text(owner_request)
    with writer(env)() as s:
        try:
            ob = edit.set_status(s, obligation_id, on=on).obligation
        except edit.ObligationError as exc:
            raise ToolInputError(str(exc)) from None
        s.commit()
        note = "Counted again." if on else "No longer counted (detection won't turn it back on)."
        return _done(ob, request, f"{note} To undo: {UNDO['on' if on else 'off']}.")


def set_card_due_day(
    env: ToolEnv,
    account_id: int,
    day_of_month: int,
    owner_request: str,
    pay_from_account_id: int | None = None,
) -> dict[str, Any]:
    """Say which day of the month a credit card is paid; the amount stays the balance owed."""
    request = owner_request_text(owner_request)
    rule = _rule(day_of_month)
    if rule is None:  # day_of_month is required, so rule_from always returns one
        raise ToolInputError("day_of_month is required")
    with writer(env)() as s:
        try:
            change = edit.set_card_due(s, account_id, rule, pay_from=pay_from_account_id)
        except edit.ObligationError as exc:
            raise ToolInputError(str(exc)) from None
        s.commit()
        verb = "Set" if change.created else "Changed"
        return _done(
            change.obligation,
            request,
            f"{verb} the card's due day; its amount is the balance owed, refreshed each sync.",
        )
