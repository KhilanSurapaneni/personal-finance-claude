"""Pull transactions and balances for linked Items (CLAUDE.md §2 Phase 1, §5).

One sync of one Item:

1. Record a ``sync_runs`` row (committed on its own, so failures are visible).
2. Page through ``/transactions/sync`` from the stored cursor until
   ``has_more`` is false, buffering every page in memory. If Plaid reports
   ``TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION``, throw the buffer away and
   restart from the stored cursor (Plaid's documented recovery).
3. Apply everything **and** the new cursor in a single DB transaction. A crash
   anywhere before the commit leaves the old cursor, so the next run simply
   re-fetches the same pages. Upserts make re-applying harmless.
4. Run post-sync hooks (transfer matching and categories) inside the
   same transaction. Items linked with Investments also refresh holdings and
   investment transactions here (``sync.investments``). Each endpoint runs
   only for the products the Item was linked with.
5. Snapshot balances for today (owner's time zone). A balance failure is logged
   on the run but doesn't undo the transactions.

Plaid errors that need the owner (expired login etc.) mark the Item
``needs_attention`` instead of raising, so one broken bank never stops the rest.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from common.config import PlaidEnv, today_local
from db.models import Item, SyncRun, Transaction
from sync import secrets
from sync.accounts import account_ids, upsert_accounts
from sync.investments import InvestmentResult, sync_investments
from sync.mapping import transaction_fields
from sync.plaid_client import PlaidClient, PlaidError, SyncPage
from sync.snapshots import snapshot_balances

log = logging.getLogger(__name__)

MAX_PAGINATION_RESTARTS = 3
MUTATION_DURING_PAGINATION = "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"

# Hook signature: (session, ids of transactions added or modified this run) -> None
PostSyncHook = Callable[[Session, set[int]], None]


@dataclass
class SyncResult:
    """Outcome of syncing one Item (no secrets)."""

    item_id: int
    added: int = 0
    modified: int = 0
    removed: int = 0
    snapshots: int = 0
    error: str | None = None
    balance_error: str | None = None
    update_status: str | None = None
    skipped: bool = False
    investments: InvestmentResult | None = None  # None = not an Investments Item

    @property
    def ok(self) -> bool:
        return self.error is None and not self.skipped


@dataclass
class _Buffered:
    added: list[dict[str, Any]] = field(default_factory=list)
    modified: list[dict[str, Any]] = field(default_factory=list)
    removed: list[dict[str, Any]] = field(default_factory=list)
    accounts: dict[str, dict[str, Any]] = field(default_factory=dict)
    next_cursor: str | None = None
    update_status: str | None = None

    def extend(self, page: SyncPage) -> None:
        self.added.extend(page.added)
        self.modified.extend(page.modified)
        self.removed.extend(page.removed)
        for acct in page.accounts:
            self.accounts[str(acct["account_id"])] = acct
        self.next_cursor = page.next_cursor
        self.update_status = page.update_status or self.update_status


def item_products(item: Item) -> set[str]:
    """Plaid products this Item was linked with (older rows: Transactions only).

    Calling ``/transactions/sync`` on an Item without Transactions would add
    (and, on a paid plan, bill) the product, so each endpoint is gated on this.
    """
    return set(item.products or ["transactions"])


def _fetch_all_pages(plaid: PlaidClient, token: Any, cursor: str | None) -> _Buffered:
    """Fetch every page after ``cursor``, restarting on mid-pagination mutations."""
    for attempt in range(1, MAX_PAGINATION_RESTARTS + 1):
        buffered = _Buffered()
        page_cursor = cursor
        try:
            while True:
                page = plaid.sync_transactions(token, page_cursor)
                buffered.extend(page)
                page_cursor = page.next_cursor
                if not page.has_more:
                    return buffered
        except PlaidError as exc:
            if exc.error_code != MUTATION_DURING_PAGINATION or attempt == MAX_PAGINATION_RESTARTS:
                raise
            log.info("Plaid data changed during pagination; restarting (attempt %d)", attempt)
    raise AssertionError("unreachable")


def _apply(
    session: Session, plaid: PlaidClient, token: Any, item: Item, data: _Buffered
) -> tuple[int, int, int, set[int]]:
    """Write buffered changes. Returns (added, modified, removed, touched txn ids)."""
    if data.accounts:
        upsert_accounts(session, item, data.accounts.values())
    ids = account_ids(session, item)

    incoming = data.added + data.modified
    if any(str(t["account_id"]) not in ids for t in incoming):
        # A transaction for an account we haven't seen yet: refresh the account list.
        upsert_accounts(session, item, plaid.get_accounts(token))
        ids = account_ids(session, item)

    plaid_ids = [str(t["transaction_id"]) for t in incoming] + [
        str(r["transaction_id"]) for r in data.removed
    ]
    existing: dict[str, Transaction] = {}
    for chunk_start in range(0, len(plaid_ids), 500):
        chunk = plaid_ids[chunk_start : chunk_start + 500]
        for row in session.scalars(
            select(Transaction).where(Transaction.plaid_transaction_id.in_(chunk))
        ):
            existing[row.plaid_transaction_id] = row

    touched: list[Transaction] = []
    for txn in incoming:
        acct_key = str(txn["account_id"])
        if acct_key not in ids:
            raise ValueError("transaction references an account Plaid did not return")
        fields = transaction_fields(txn)
        found = existing.get(fields["plaid_transaction_id"])
        if found is None:
            found = Transaction(account_id=ids[acct_key], **fields)
            session.add(found)
            existing[found.plaid_transaction_id] = found
        else:
            found.account_id = ids[acct_key]
            for key, value in fields.items():
                setattr(found, key, value)
            found.removed_at = None  # re-added after an earlier removal
        touched.append(found)

    now = datetime.now(UTC)
    removed = 0
    for rem in data.removed:
        gone = existing.get(str(rem["transaction_id"]))
        if gone is not None and gone.removed_at is None:
            gone.removed_at = now
            removed += 1

    session.flush()
    return len(data.added), len(data.modified), removed, {t.id for t in touched}


def _finish_run(session_factory: sessionmaker[Session], run_id: int, result: SyncResult) -> None:
    with session_factory() as session:
        run = session.get(SyncRun, run_id)
        if run is not None:
            run.finished_at = datetime.now(UTC)
            run.added, run.modified, run.removed = result.added, result.modified, result.removed
            run.error = result.error or result.balance_error
            session.commit()


def _mark_item_error(
    session_factory: sessionmaker[Session], item_id: int, code: str, needs_attention: bool
) -> None:
    with session_factory() as session:
        item = session.get(Item, item_id)
        if item is not None:
            item.last_error = code
            if needs_attention:
                item.status = "needs_attention"
            session.commit()


def _parse_time(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _refresh_item_metadata(
    session_factory: sessionmaker[Session], plaid: PlaidClient, token: Any, item_id: int
) -> None:
    """Record when the bank's consent expires. Best effort: never fails the sync."""
    try:
        meta = plaid.get_item(token)
        expires = _parse_time(meta.get("consent_expiration_time"))
    except (PlaidError, ValueError) as exc:
        log.warning("Item metadata for item %s unavailable: %s", item_id, exc)
        return
    with session_factory() as session:
        item = session.get(Item, item_id)
        if item is not None and item.consent_expires_at != expires:
            item.consent_expires_at = expires
            session.commit()


def sync_item(
    session_factory: sessionmaker[Session],
    plaid: PlaidClient,
    env: PlaidEnv,
    item_id: int,
    *,
    hooks: Iterable[PostSyncHook] = (),
    balances: bool = True,
) -> SyncResult:
    """Sync one Item's transactions (and balances). Never raises for Plaid errors."""
    result = SyncResult(item_id=item_id)

    with session_factory() as session:
        item = session.get(Item, item_id)
        if item is None:
            raise ValueError(f"no item {item_id}")
        if item.status == "revoked" or item.plaid_env != env.value or item.source != "plaid":
            result.skipped = True
            return result
        run = SyncRun(item_id=item_id, started_at=datetime.now(UTC))
        session.add(run)
        session.commit()
        run_id = run.id

    try:
        token = secrets.get_access_token(item_id, env)
    except secrets.MissingSecretError:
        result.error = "TOKEN_MISSING"
        _mark_item_error(session_factory, item_id, result.error, needs_attention=True)
        _finish_run(session_factory, run_id, result)
        return result

    try:
        with session_factory() as session:
            item = session.get(Item, item_id)
            if item is None:
                raise ValueError(f"item {item_id} disappeared during sync")
            products = item_products(item)
            data = _Buffered()
            added = modified = removed = 0
            if "transactions" in products:
                data = _fetch_all_pages(plaid, token, item.transactions_cursor)
                added, modified, removed, touched = _apply(session, plaid, token, item, data)
                for hook in hooks:
                    hook(session, touched)
                item.transactions_cursor = data.next_cursor
            if "investments" in products:
                result.investments = sync_investments(session, plaid, token, item, today_local())
            item.last_synced_at = datetime.now(UTC)
            item.last_error = None
            if item.status == "needs_attention":
                item.status = "ok"
            session.commit()
        result.added, result.modified, result.removed = added, modified, removed
        result.update_status = data.update_status
    except PlaidError as exc:
        result.error = exc.error_code
        _mark_item_error(
            session_factory, item_id, exc.error_code, exc.needs_reauth or exc.item_gone
        )
        _finish_run(session_factory, run_id, result)
        log.warning("Sync of item %s failed: %s", item_id, exc)
        return result
    except Exception as exc:
        result.error = type(exc).__name__
        _mark_item_error(session_factory, item_id, result.error, needs_attention=False)
        _finish_run(session_factory, run_id, result)
        raise

    _refresh_item_metadata(session_factory, plaid, token, item_id)

    if balances:
        try:
            with session_factory() as session:
                result.snapshots = snapshot_balances(session, plaid, token, item_id, today_local())
                session.commit()
        except PlaidError as exc:
            result.balance_error = f"BALANCE:{exc.error_code}"
            log.warning("Balance snapshot for item %s failed: %s", item_id, exc)

    _finish_run(session_factory, run_id, result)
    log.info(
        "Synced item %s: +%d ~%d -%d, %d balance snapshots",
        item_id,
        result.added,
        result.modified,
        result.removed,
        result.snapshots,
    )
    return result


def sync_all(
    session_factory: sessionmaker[Session],
    plaid: PlaidClient,
    env: PlaidEnv,
    *,
    hooks: Iterable[PostSyncHook] = (),
    balances: bool = True,
) -> list[SyncResult]:
    """Sync every active Item in ``env``. One Item's failure never stops the others."""
    with session_factory() as session:
        item_ids = list(
            session.scalars(
                select(Item.id)
                .where(
                    Item.status != "revoked", Item.plaid_env == env.value, Item.source == "plaid"
                )
                .order_by(Item.id)
            )
        )
    results: list[SyncResult] = []
    for item_id in item_ids:
        try:
            results.append(
                sync_item(session_factory, plaid, env, item_id, hooks=hooks, balances=balances)
            )
        except Exception:
            log.exception("Unexpected error syncing item %s", item_id)
            results.append(SyncResult(item_id=item_id, error="UNEXPECTED"))
    return results
