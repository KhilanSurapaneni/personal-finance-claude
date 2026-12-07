"""Subscription watch: new, repriced and stopped monthly charges (Phase 5, chunk 36)."""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy.orm import Session

from db.migrate import ensure_views
from db.models import Account
from db.queries.spending import subscription_changes, watch_note
from tests import factories as f

TODAY = dt.date(2026, 12, 5)


@pytest.fixture
def card(session: Session, migrated_url: str) -> Account:
    ensure_views(migrated_url)
    return f.account(session, type="credit", name="Card", mask="3333")


def charges(session: Session, acct: Account, merchant: str, items: list[tuple[str, int]]) -> None:
    for on, cents in items:
        f.txn(session, acct, cents, on, merchant=merchant, kind="spend")
    session.commit()


def kinds(session: Session) -> dict[str, tuple[str, int, int | None]]:
    return {
        c.merchant or "": (c.kind, c.amount_cents, c.previous_cents)
        for c in subscription_changes(session, TODAY)
    }


def test_price_up_and_down(session: Session, card: Account) -> None:
    months = ["2026-08-10", "2026-09-10", "2026-10-10", "2026-11-10"]
    charges(session, card, "Streamer", list(zip(months, [1_549, 1_549, 1_549, 1_799], strict=True)))
    charges(session, card, "Cloud Box", list(zip(months, [999, 999, 999, 499], strict=True)))
    found = kinds(session)
    assert found["Streamer"] == ("price_up", 1_799, 1_549)
    assert found["Cloud Box"] == ("price_down", 499, 999)


def test_small_wobble_is_not_a_price_change(session: Session, card: Account) -> None:
    months = ["2026-08-10", "2026-09-10", "2026-10-10", "2026-11-10"]
    charges(session, card, "Power Co", list(zip(months, [8_000, 8_100, 8_050, 8_150], strict=True)))
    assert kinds(session) == {}


def test_new_monthly_charge(session: Session, card: Account) -> None:
    charges(session, card, "Gym", [("2026-10-20", 4_000), ("2026-11-20", 4_000)])
    charges(session, card, "Once", [("2026-11-01", 4_000)])  # one charge isn't a subscription
    assert kinds(session) == {"Gym": ("new", 4_000, None)}
    change = subscription_changes(session, TODAY)[0]
    assert change.date == dt.date(2026, 10, 20)


def test_stopped_after_a_steady_run(session: Session, card: Account) -> None:
    charges(
        session,
        card,
        "Old App",
        [("2026-06-15", 699), ("2026-07-15", 699), ("2026-08-15", 699), ("2026-09-15", 699)],
    )
    charges(
        session, card, "Ancient", [("2026-01-15", 699), ("2026-02-15", 699), ("2026-03-15", 699)]
    )
    assert kinds(session) == {"Old App": ("stopped", 699, None)}


def test_several_charges_in_a_month_are_not_watched(session: Session, card: Account) -> None:
    charges(
        session,
        card,
        "Coffee",
        [("2026-10-20", 500), ("2026-10-22", 500), ("2026-11-20", 500), ("2026-11-21", 500)],
    )
    assert kinds(session) == {}


def test_note_has_counts_but_no_merchant(session: Session, card: Account) -> None:
    charges(session, card, "Gym", [("2026-10-20", 4_000), ("2026-11-20", 4_000)])
    note = watch_note(subscription_changes(session, TODAY))
    assert note == "Subscription watch: 1 new monthly charge."
    assert watch_note([]) is None
