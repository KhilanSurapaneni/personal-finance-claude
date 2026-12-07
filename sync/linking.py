"""Register a newly linked Plaid Item (CLAUDE.md §2 Phase 1, §7.1).

Order of operations matters because, on the Trial plan, every access token
counts against a 10-Item cap and removing an Item does not free its slot:

1. **Duplicate guard before exchanging.** If this institution is already linked
   with any of the same account masks, refuse and point to update mode. The
   public token is simply left to expire, so no new access token is created.
2. **Exchange** the public token for an access token.
3. **Persist the token immediately**: insert the Item row (flush, to get its id),
   write the token to the Keychain keyed by that id, then commit. If the commit
   fails the Keychain entry is removed so nothing is orphaned.
4. Fetch accounts from Plaid (authoritative names/masks/types) and store them.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from common.config import PlaidEnv
from db.models import Account, Institution, Item
from sync import secrets
from sync.mapping import account_fields, clean_mask
from sync.plaid_client import ALLOWED_PRODUCTS, PlaidClient

log = logging.getLogger(__name__)

DEFAULT_PRODUCTS = ("transactions",)
# Fidelity and other brokerages: holdings and trades; Transactions too where the
# institution has a cash account that supports it.
INVESTMENT_PRODUCTS = ("investments",)
INVESTMENT_OPTIONAL_PRODUCTS = ("transactions",)


def granted_products(item_info: dict[str, Any], requested: Iterable[str]) -> list[str]:
    """Products Plaid actually added to the Item (optional ones may be missing).

    Falls back to what was requested if Plaid's answer has none. Only
    read-only products this app allows are kept.
    """
    raw = item_info.get("products") or item_info.get("billed_products") or []
    names = [str(getattr(p, "value", p)).lower() for p in raw] if isinstance(raw, list) else []
    kept = sorted({p for p in names if p in ALLOWED_PRODUCTS})
    return kept or list(requested)


class MixedEnvironmentError(RuntimeError):
    """This database already holds Items from a different Plaid environment."""


def check_environment(session: Session, env: PlaidEnv) -> None:
    """Refuse to mix Sandbox and Production data in one database (CLAUDE.md §15)."""
    other = session.scalars(
        select(Item.plaid_env).where(Item.plaid_env != env.value).limit(1)
    ).first()
    if other is not None:
        raise MixedEnvironmentError(
            f"This database already holds {other} Items; refusing to add {env.value} data. "
            "Point DATABASE_URL at a separate database file for each Plaid environment."
        )


class DuplicateItemError(RuntimeError):
    """The institution and accounts are already linked; repair instead of relinking."""

    def __init__(self, item_id: int, institution_name: str, masks: set[str]) -> None:
        self.item_id = item_id
        self.institution_name = institution_name
        self.masks = masks
        shown = ", ".join(f"…{m}" for m in sorted(masks))
        super().__init__(
            f"{institution_name} is already linked as item {item_id} (accounts {shown}). "
            "Relinking would create a duplicate Item; repair it with Link update mode instead."
        )


class ItemCapError(RuntimeError):
    """Linking would exceed the plan's Production Item cap (Trial: 10, never freed)."""

    def __init__(self, used: int, cap: int) -> None:
        self.used, self.cap = used, cap
        super().__init__(
            f"All {cap} Production Item slots are used ({used} Items created; removing an "
            "Item never frees a slot on the Trial plan). Repair broken Items with update mode."
        )


def items_used(session: Session, env: PlaidEnv) -> int:
    """Plaid Items ever created in ``env`` (revoked ones still count; CSV imports don't)."""
    return (
        session.scalar(
            select(func.count(Item.id)).where(Item.plaid_env == env.value, Item.source == "plaid")
        )
        or 0
    )


def check_item_cap(session: Session, env: PlaidEnv, cap: int) -> None:
    """Raise ``ItemCapError`` if another Production Item would exceed ``cap`` (0 = no cap)."""
    if env is not PlaidEnv.PRODUCTION or cap <= 0:
        return
    used = items_used(session, env)
    if used >= cap:
        raise ItemCapError(used, cap)


@dataclass(frozen=True)
class LinkMetadata:
    """What Plaid Link's onSuccess callback tells us (used only for the duplicate guard)."""

    institution_id: str | None = None
    institution_name: str | None = None
    account_masks: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class LinkedItem:
    """Summary of a newly registered Item (no secrets)."""

    item_id: int
    institution_name: str
    account_count: int


def find_duplicate(
    session: Session, institution_id: str | None, masks: Iterable[str]
) -> DuplicateItemError | None:
    """Return a ``DuplicateItemError`` if an active Item already covers these accounts."""
    if not institution_id:
        return None
    incoming = {m for m in (clean_mask(x) for x in masks) if m}
    rows = session.execute(
        select(Item.id, Institution.name, Account.mask)
        .join(Institution, Institution.id == Item.institution_id)
        .outerjoin(Account, Account.item_id == Item.id)
        .where(Institution.plaid_institution_id == institution_id, Item.status != "revoked")
    ).all()
    if not rows:
        return None
    by_item: dict[int, tuple[str, set[str]]] = {}
    for item_id, name, mask in rows:
        entry = by_item.setdefault(item_id, (name, set()))
        if mask:
            entry[1].add(mask)
    for item_id, (name, existing) in by_item.items():
        overlap = existing & incoming
        # Same institution and (overlapping accounts, or we can't tell) → duplicate.
        if overlap or not incoming or not existing:
            return DuplicateItemError(item_id, name, overlap or existing)
    return None


def _get_or_create_institution(session: Session, plaid_id: str, name: str) -> Institution:
    inst = session.scalars(
        select(Institution).where(Institution.plaid_institution_id == plaid_id)
    ).one_or_none()
    if inst is None:
        inst = Institution(plaid_institution_id=plaid_id, name=name)
        session.add(inst)
        session.flush()
    elif name and inst.name != name:
        inst.name = name
    return inst


def register_linked_item(
    session: Session,
    plaid: PlaidClient,
    env: PlaidEnv,
    public_token: str,
    metadata: LinkMetadata | None = None,
    products: Iterable[str] = DEFAULT_PRODUCTS,
    *,
    item_cap: int = 0,
) -> LinkedItem:
    """Exchange ``public_token`` and record the Item, its token and its accounts.

    Every guard runs before the exchange, because the exchange is what creates
    a permanent access token (and, in Production, uses up a plan slot).
    """
    meta = metadata or LinkMetadata()
    check_environment(session, env)
    check_item_cap(session, env, item_cap)
    duplicate = find_duplicate(session, meta.institution_id, meta.account_masks)
    if duplicate is not None:
        raise duplicate

    exchange = plaid.exchange_public_token(public_token)
    token = exchange.access_token

    item_info = plaid.get_item(token)
    institution_id = meta.institution_id or str(item_info.get("institution_id") or "unknown")
    institution_name = meta.institution_name or item_info.get("institution_name") or institution_id

    inst = _get_or_create_institution(session, institution_id, str(institution_name))
    item = Item(
        institution_id=inst.id,
        plaid_item_id=exchange.plaid_item_id,
        plaid_env=env.value,
        status="ok",
        products=granted_products(item_info, products),
        consented_at=datetime.now(UTC),
    )
    session.add(item)
    session.flush()  # assigns item.id without committing

    secrets.set_access_token(item.id, token.get_secret_value(), env)
    try:
        session.commit()
    except Exception:
        session.rollback()
        secrets.delete_access_token(item.id, env)
        log.error(
            "Item %s exchanged but could not be saved; Plaid item id ends …%s",
            item.id,
            exchange.plaid_item_id[-6:],
        )
        raise

    accounts = plaid.get_accounts(token)
    for acct in accounts:
        session.add(Account(item_id=item.id, **account_fields(acct)))
    session.commit()
    log.info("Linked item %s (%s) with %d accounts", item.id, inst.name, len(accounts))
    return LinkedItem(item_id=item.id, institution_name=inst.name, account_count=len(accounts))
