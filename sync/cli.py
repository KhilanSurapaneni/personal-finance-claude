"""Command-line interface for the sync service.

uv run python -m sync.cli setup                # first-run wizard; safe to re-run
uv run python -m sync.cli secrets status
uv run python -m sync.cli secrets set-plaid --env sandbox
uv run python -m sync.cli secrets verify
uv run python -m sync.cli db upgrade
uv run python -m sync.cli link                 # opens the local Link page
uv run python -m sync.cli link-sandbox         # Sandbox only, no browser
uv run python -m sync.cli items
uv run python -m sync.cli sync [--item ID]     # pull transactions + balances now
uv run python -m sync.cli daemon               # sync every 30 minutes
uv run python -m sync.cli transfers [--show-unconfirmed]
uv run python -m sync.cli rules list
uv run python -m sync.cli rules add --bucket Rent --merchant "ACME PROPERTY"
uv run python -m sync.cli rules disable ID | enable ID
uv run python -m sync.cli rules apply       # re-run transfers + categories
uv run python -m sync.cli reset-data [--yes-really]   # wipe data, keep bank connections
    uv run python -m sync.cli launchd install | uninstall | status
"""

from __future__ import annotations

import contextlib
import datetime as dt
import getpass
import logging
import os
import platform
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import typer
import uvicorn
from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from common.config import PlaidEnv, Settings, get_settings, in_container, now_local
from common.redact import install_redaction
from db import backups as backups_q
from db import obligations_edit, profile, schedule, transfer_decisions
from db.migrate import ensure_views, is_at_head, upgrade_to_head
from db.models import (
    FACT_TOPICS,
    Account,
    AuditLog,
    CategoryRule,
    Institution,
    Item,
    Obligation,
    ProfileFact,
    Transaction,
    TransferLink,
)
from db.queries import forecast as forecast_q
from db.queries import holdings as holdings_q
from db.queries import obligations as upcoming_q
from db.queries import setup as setup_q
from db.queries import transfers as transfers_q
from db.session import get_engine, make_session_factory
from sync import (
    apple_card_csv,
    backup,
    launchd,
    obligations,
    reconcile,
    reset,
    secrets,
    setup_state,
    setup_wizard,
)
from sync.link_app import RepairTarget, create_app
from sync.linking import (
    DEFAULT_PRODUCTS,
    INVESTMENT_OPTIONAL_PRODUCTS,
    INVESTMENT_PRODUCTS,
    DuplicateItemError,
    ItemCapError,
    LinkMetadata,
    MixedEnvironmentError,
    check_item_cap,
    find_duplicate,
    items_used,
    register_linked_item,
)
from sync.plaid_client import GONE_CODES, PlaidClient, PlaidError
from sync.rules.apply_transfers import check_invariants
from sync.rules.categories import (
    RULE_BUCKETS,
    InvalidRuleError,
    seed_default_rules,
    validate_rule,
)
from sync.rules.ledger import LedgerSummary, apply_ledger_rules, ledger_hook, run_requested
from sync.scheduler import (
    DEFAULT_INTERVAL_MINUTES,
    RULES_JOB_ID,
    add_backup_job,
    add_interval_job,
    build_scheduler,
)
from sync.secret_file import SecretFile, SecretFileError
from sync.worker import SyncResult, sync_all, sync_item

# Ledger rules run inside every sync's DB transaction, in this order.
HOOKS = (ledger_hook,)

LINK_PORT = 8611
CONSENT_NOTICE = dt.timedelta(days=30)  # `items` mentions consent expiring this soon
SANDBOX_DEFAULT_INSTITUTION = "ins_109508"  # "First Platypus Bank" (non-OAuth Sandbox bank)

app = typer.Typer(no_args_is_help=True, help="Personal finance sync service.")
secrets_app = typer.Typer(
    no_args_is_help=True, help="Manage Plaid credentials and access tokens in the secret store."
)
app.add_typer(secrets_app, name="secrets")
launchd_app = typer.Typer(no_args_is_help=True, help="Background sync at login (macOS).")
app.add_typer(launchd_app, name="launchd")
db_app = typer.Typer(no_args_is_help=True, help="Database maintenance.")
app.add_typer(db_app, name="db")
rules_app = typer.Typer(no_args_is_help=True, help="Category rules (big buckets).")
app.add_typer(rules_app, name="rules")
accounts_app = typer.Typer(no_args_is_help=True, help="Accounts and their display names.")
app.add_typer(accounts_app, name="accounts")
facts_app = typer.Typer(
    no_args_is_help=True, help="What Claude remembers about you (approve first)."
)
app.add_typer(facts_app, name="facts")
obligations_app = typer.Typer(
    no_args_is_help=True, help="Bills, card payments and income coming up (for forecasts)."
)
app.add_typer(obligations_app, name="obligations")
backup_app = typer.Typer(
    invoke_without_command=True, help="Local backups of the database (made every night)."
)
app.add_typer(backup_app, name="backup")
BACKUP_CATCH_UP = dt.timedelta(hours=24)  # the daemon backs up at start if the last is older
DISPLAY_NAME_MAX = 60


@app.callback()
def _main() -> None:
    install_redaction()
    logging.getLogger("alembic").setLevel(logging.WARNING)


@secrets_app.command("set-plaid")
def set_plaid(
    env: PlaidEnv = typer.Option(..., help="Plaid environment these keys belong to."),  # noqa: B008
) -> None:
    """Store Plaid client_id and secret in the secret store (input is hidden)."""
    client_id = typer.prompt("Plaid client_id", hide_input=True).strip()
    secret = typer.prompt("Plaid secret", hide_input=True).strip()
    try:
        secrets.set_plaid_credentials(client_id, secret, env)
    except SecretFileError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Saved Plaid {env.value} credentials to {secrets.store_label()}.")
    _note_keys()


@secrets_app.command("status")
def status() -> None:
    """Show where secrets are kept and which Plaid credentials are stored (never values)."""
    typer.echo(f"secret store: {secrets.store_label()}")
    for env in PlaidEnv:
        state = "set" if secrets.has_plaid_credentials(env) else "missing"
        typer.echo(f"plaid {env.value:<10} credentials: {state}")


@secrets_app.command("verify")
def verify(
    env: PlaidEnv | None = typer.Option(  # noqa: B008
        None, help="Check one environment (default: every environment with stored keys)."
    ),
) -> None:
    """Check stored keys against Plaid by creating a throwaway Link token.

    Creating a Link token needs valid keys but creates no Item, so it never
    counts against the Trial plan's Item limit.
    """
    envs = [env] if env else list(PlaidEnv)
    failed = False
    for e in envs:
        if not secrets.has_plaid_credentials(e):
            typer.echo(f"plaid {e.value:<10} skipped (no credentials stored)")
            failed = failed or env is not None
            continue
        client = PlaidClient(e, secrets.get_plaid_credentials(e))
        try:
            client.create_link_token("credential-check")
        except PlaidError as exc:
            failed = True
            typer.echo(f"plaid {e.value:<10} FAILED: {exc.error_type}/{exc.error_code}")
        else:
            typer.echo(f"plaid {e.value:<10} OK")
    if failed:
        raise typer.Exit(code=1)


def _known_item_ids() -> list[int]:
    """Item ids in the configured database (to find their access tokens)."""
    _ready_db()
    with make_session_factory(get_engine())() as session:
        return list(session.scalars(select(Item.id)))


@secrets_app.command("export")
def secrets_export(
    to: Path = typer.Option(..., "--to", help="Secrets file to write (JSON)."),  # noqa: B008
    age: str = typer.Option(
        "", help="age public key(s), comma-separated: encrypt the file with sops."
    ),
    force: bool = typer.Option(False, help="Overwrite an existing file."),
) -> None:
    """Copy Plaid keys and access tokens from the secret store into a file.

    For moving to another host or backend (then `secrets import` there, or set
    SECRETS_BACKEND=file). Tokens are the ones for Items in this database; the
    same Items keep working, nothing is relinked. Values are never printed.
    """
    target = SecretFile(to, age)
    if target.exists() and not force:
        typer.echo(f"{to} already exists; pass --force to overwrite it.", err=True)
        raise typer.Exit(code=1)
    try:
        entries = secrets.export_entries(list(PlaidEnv), _known_item_ids())
        if not entries:
            typer.echo(f"Nothing to export: {secrets.store_label()} has no Plaid secrets.")
            raise typer.Exit(code=1)
        target.write(entries)
    except SecretFileError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    n = secrets.count_entries(entries)
    form = "encrypted with sops" if age else "plain JSON, owner-only (chmod 600)"
    typer.echo(
        f"Exported {n.credentials} credential value(s) and {n.access_tokens} access "
        f"token(s) to {to} ({form})."
    )
    if not age:
        typer.echo(
            "Keep this file on an encrypted disk, move it over SSH, and delete it once "
            "imported; or re-run with --age to encrypt it."
        )


@secrets_app.command("import")
def secrets_import(
    source: Path = typer.Option(..., "--from", help="Secrets file to read."),  # noqa: B008
    replace: bool = typer.Option(False, help="Overwrite values already in the store."),
) -> None:
    """Copy Plaid keys and access tokens from a file into the secret store."""
    settings = get_settings()
    if (
        settings.secrets_backend.value == "file"
        and Path(settings.secrets_file).expanduser().resolve() == source.expanduser().resolve()
    ):
        typer.echo("That file is already the secret store; nothing to import.", err=True)
        raise typer.Exit(code=1)
    try:
        entries = SecretFile(source).read()
        written = secrets.import_entries(entries, replace=replace)
    except (SecretFileError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None
    total = secrets.count_entries(entries)
    skipped = (total.credentials + total.access_tokens) - (
        written.credentials + written.access_tokens
    )
    typer.echo(
        f"Imported {written.credentials} credential value(s) and {written.access_tokens} "
        f"access token(s) into {secrets.store_label()}."
    )
    if skipped:
        typer.echo(f"Kept {skipped} value(s) already in the store (use --replace to overwrite).")
    _note_keys()


def _client(env: PlaidEnv) -> PlaidClient:
    try:
        return PlaidClient(env, secrets.get_plaid_credentials(env))
    except secrets.MissingSecretError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from None


def _lock_down_sqlite(url: str) -> None:
    """Make the SQLite database (and its WAL files) readable by the owner only."""
    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite" or not parsed.database:
        return
    for suffix in ("", "-wal", "-shm"):
        path = f"{parsed.database}{suffix}"
        if os.path.exists(path):
            os.chmod(path, 0o600)


def _ready_db() -> None:
    url = get_settings().database_url
    if upgrade_to_head(url):
        typer.echo("Database migrated to the latest schema.")
    if ensure_views(url):
        typer.echo("Views rebuilt from db/views.sql.")
    seeded = 0
    if get_settings().enable_categories:
        with make_session_factory(get_engine())() as session:
            seeded = seed_default_rules(session)
            session.commit()
    if seeded:
        typer.echo(f"Added {seeded} default category rules (see `rules list`).")
    _lock_down_sqlite(url)
    _note_keys()


def _note_keys() -> None:
    """Tell the dashboard and Claude whether Plaid keys are stored (yes/no, never values).

    Only when the database is already migrated: storing keys doesn't create it.
    """
    url = get_settings().database_url
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite" and not Path(parsed.database or "").is_file():
        return  # don't create an empty database file just to note this
    if not is_at_head(url):
        return
    with make_session_factory(get_engine())() as session:
        setup_state.record_plaid_keys(session, dt.datetime.now(dt.UTC))
        session.commit()


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Create or migrate the database to the latest schema."""
    _ready_db()
    typer.echo("Database is up to date.")


def _link_bind(container: bool) -> str:
    """Where the Link page listens: 127.0.0.1, or the container's own interface.

    In a container, 127.0.0.1 is unreachable from the host, so ``--container``
    listens on the container's private network; Compose publishes the port to
    the host's 127.0.0.1 only, and the page still accepts only requests
    addressed to 127.0.0.1/localhost. Refused outside the image.
    """
    if not container:
        return "127.0.0.1"
    if os.environ.get("FINANCE_IN_CONTAINER") != "1":
        typer.echo("--container is only for the Docker image (docs/docker.md).", err=True)
        raise typer.Exit(code=2)
    return "0.0.0.0"  # noqa: S104 (container-private; host side is 127.0.0.1 only)


@app.command("link")
def link(
    port: int = typer.Option(LINK_PORT, help="Local port for the Link page."),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open the browser."),
    container: bool = typer.Option(
        False,
        "--container",
        help="Inside the Docker image only: listen on the container's own network so a "
        "port published to the host's 127.0.0.1 (or an SSH tunnel) reaches the page.",
    ),
    investments: bool = typer.Option(
        False,
        "--investments",
        help="Link a brokerage (e.g. Fidelity) for holdings and trades, plus "
        "transactions where it has a cash account.",
    ),
) -> None:
    """Open the local Plaid Link page to connect an institution (Ctrl+C to stop).

    In Production each run links at most one institution, after you confirm
    how many plan slots are used.
    """
    bind = _link_bind(container)
    settings = get_settings()
    env = settings.plaid_env
    plaid = _client(env)
    _ready_db()
    factory = make_session_factory(get_engine())
    max_links: int | None = None
    if env is PlaidEnv.PRODUCTION:
        with factory() as session:
            used = items_used(session, env)
            try:
                check_item_cap(session, env, settings.plaid_item_cap)
            except ItemCapError as exc:
                typer.echo(f"Not linking: {exc}", err=True)
                raise typer.Exit(code=1) from None
        cap = settings.plaid_item_cap
        typer.echo(f"PRODUCTION: real accounts, database {settings.database_url}")
        if cap:
            typer.echo(
                f"Linking uses 1 of {cap} plan slots ({used} used, {cap - used - 1} left after). "
                "Slots are never freed, so don't relink an institution that's already here."
            )
        if investments:
            typer.echo(
                "Products: Investments (holdings, trades), plus Transactions where "
                "supported. Both are in the Trial plan; on a paid plan they're billed "
                "monthly per Item."
            )
        if not typer.confirm("Link one institution now?", default=False):
            raise typer.Exit(code=1)
        max_links = 1
    products, optional = (
        (INVESTMENT_PRODUCTS, INVESTMENT_OPTIONAL_PRODUCTS)
        if investments
        else (DEFAULT_PRODUCTS, ())
    )
    web = create_app(
        plaid,
        factory,
        env,
        port=port,
        item_cap=settings.plaid_item_cap,
        max_links=max_links,
        products=products,
        optional_products=optional,
    )
    url = f"http://127.0.0.1:{port}/"
    typer.echo(f"Link page ({env.value}): {url}  — press Ctrl+C when done.")
    if open_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    uvicorn.run(web, host=bind, port=port, log_level="warning")


@app.command("relink")
def relink(
    item_id: int = typer.Argument(..., help="Item id from `sync.cli items`."),
    accounts: bool = typer.Option(
        False, "--accounts", help="Also let me add or remove accounts at this bank."
    ),
    port: int = typer.Option(LINK_PORT, help="Local port for the Link page."),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open the browser."),
    container: bool = typer.Option(
        False,
        "--container",
        help="Inside the Docker image only: listen on the container's own network so a "
        "port published to the host's 127.0.0.1 (or an SSH tunnel) reaches the page.",
    ),
) -> None:
    """Reconnect a bank that needs you to sign in again (Plaid Link update mode).

    Repairs the existing connection: same Item, all history kept, no plan slot
    used. Never links a new institution. Syncs the bank right after.
    """
    bind = _link_bind(container)
    env = get_settings().plaid_env
    plaid = _client(env)
    _ready_db()
    factory = make_session_factory(get_engine())
    with factory() as session:
        row = session.execute(
            select(Item, Institution.name)
            .join(Institution, Institution.id == Item.institution_id)
            .where(Item.id == item_id)
        ).first()
    if row is None:
        typer.echo(f"No item {item_id}. See `sync.cli items`.", err=True)
        raise typer.Exit(code=1)
    item, name = row
    if item.source != "plaid" or item.status == "revoked" or item.plaid_env != env.value:
        reason = (
            "it's imported from CSV"
            if item.source != "plaid"
            else "it was revoked"
            if item.status == "revoked"
            else f"it belongs to {item.plaid_env}, not {env.value}"
        )
        typer.echo(f"Can't reconnect {name}: {reason}.", err=True)
        raise typer.Exit(code=1)
    if item.last_error in GONE_CODES:
        typer.echo(
            f"Plaid no longer recognizes {name}'s connection ({item.last_error}), so it can't be "
            "repaired. Linking it again uses a new plan slot; check `sync.cli items` first.",
            err=True,
        )
        raise typer.Exit(code=1)
    try:
        token = secrets.get_access_token(item_id, env)
    except secrets.MissingSecretError:
        typer.echo(
            f"No access token for {name} in the secret store; it can't be repaired.", err=True
        )
        raise typer.Exit(code=1) from None

    server: uvicorn.Server | None = None

    def stop() -> None:
        if server is not None:
            server.should_exit = True

    web = create_app(
        plaid,
        factory,
        env,
        port=port,
        repair=RepairTarget(
            item_id=item_id,
            institution=name,
            access_token=token,
            account_selection=accounts,
            on_done=stop,
        ),
    )
    server = uvicorn.Server(uvicorn.Config(web, host=bind, port=port, log_level="warning"))
    url = f"http://127.0.0.1:{port}/"
    state = f"status {item.status}" + (f", last error {item.last_error}" if item.last_error else "")
    typer.echo(f"Reconnect {name} (item {item_id}, {state}): {url}")
    typer.echo("No new plan slot is used. Press Ctrl+C to cancel.")
    if open_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    server.run()
    if not web.state.repaired:
        typer.echo("Not reconnected; nothing changed.")
        raise typer.Exit(code=1)
    typer.echo(f"Reconnected {name}. Syncing it now…")
    result = sync_item(factory, plaid, env, item_id, hooks=HOOKS)
    _print_result(result)
    if result.error:
        raise typer.Exit(code=1)


@app.command("link-sandbox")
def link_sandbox(
    institution: str = typer.Option(SANDBOX_DEFAULT_INSTITUTION, help="Sandbox institution id."),
    investments: bool = typer.Option(
        False, "--investments", help="Link with Investments + Transactions (test brokerage data)."
    ),
) -> None:
    """Sandbox only: link a test bank without the browser (Plaid's test data)."""
    env = get_settings().plaid_env
    if env is not PlaidEnv.SANDBOX:
        typer.echo("link-sandbox only works with PLAID_ENV=sandbox.", err=True)
        raise typer.Exit(code=1)
    plaid = _client(env)
    _ready_db()
    meta = LinkMetadata(institution_id=institution)
    with make_session_factory(get_engine())() as session:
        duplicate = find_duplicate(session, institution, [])
        if duplicate is not None:
            typer.echo(f"Not linked: {duplicate}", err=True)
            raise typer.Exit(code=1)
        products = (
            INVESTMENT_PRODUCTS + INVESTMENT_OPTIONAL_PRODUCTS if investments else DEFAULT_PRODUCTS
        )
        public_token = plaid.sandbox_create_public_token(institution, products)
        try:
            linked = register_linked_item(session, plaid, env, public_token, meta, products)
        except (DuplicateItemError, MixedEnvironmentError, PlaidError) as exc:
            typer.echo(f"Not linked: {exc}", err=True)
            raise typer.Exit(code=1) from None
    typer.echo(
        f"Linked {linked.institution_name} as item {linked.item_id} "
        f"with {linked.account_count} accounts."
    )


@app.command("items")
def items() -> None:
    """List linked Items with status, last sync, token and anything that needs you."""
    settings = get_settings()
    env = settings.plaid_env
    _ready_db()
    with make_session_factory(get_engine())() as session:
        rows = session.execute(
            select(Item, Institution.name, func.count(Account.id))
            .join(Institution, Institution.id == Item.institution_id)
            .outerjoin(Account, Account.item_id == Item.id)
            .group_by(Item.id, Institution.name)
            .order_by(Item.id)
        ).all()
    if not rows:
        typer.echo("No linked items yet. Run: uv run python -m sync.cli link")
        return
    now = dt.datetime.now(dt.UTC)
    todo: list[str] = []
    typer.echo(f"{'ID':>3}  {'INSTITUTION':<24} {'STATUS':<16} {'ACCTS':>5}  TOKEN  LAST SYNC")
    for item, name, n in rows:
        if item.source == "csv":
            token = "csv"  # noqa: S105 (a label: imported from a file, no token)
        else:
            token = "yes" if secrets.has_access_token(item.id, env) else "NO"
        synced = item.last_synced_at
        last = synced.astimezone(settings.zone).strftime("%Y-%m-%d %H:%M") if synced else "never"
        extra = f"  ({item.last_error})" if item.last_error else ""
        typer.echo(
            f"{item.id:>3}  {name[:24]:<24} {item.status:<16} {n:>5}  {token:<5}  {last}{extra}"
        )
        if item.status == "needs_attention" and item.last_error not in GONE_CODES:
            todo.append(f"{name}: sign in again with `sync.cli relink {item.id}`")
        elif item.status == "needs_attention":
            todo.append(f"{name}: Plaid no longer has this connection; it must be linked again")
        expires = item.consent_expires_at
        if expires is not None and item.status != "revoked" and expires - now <= CONSENT_NOTICE:
            todo.append(
                f"{name}: bank consent expires {expires.astimezone(settings.zone):%Y-%m-%d}; "
                f"renew with `sync.cli relink {item.id}`"
            )
    for line in todo:
        typer.echo(f"  ! {line}")
    _print_backup_line(now)
    cap = settings.plaid_item_cap
    if env is PlaidEnv.PRODUCTION and cap:
        with make_session_factory(get_engine())() as session:
            used = items_used(session, env)
        typer.echo(f"\nPlan slots: {used} of {cap} used (removing an Item never frees one).")


def _print_backup_line(now: dt.datetime) -> None:
    db_file = backups_q.sqlite_file(get_settings().database_url)
    if db_file is None:
        return
    info = backups_q.summary(db_file, now)
    last = info["last_at"]
    when = (
        last.astimezone(get_settings().zone).strftime("%Y-%m-%d %H:%M")
        if isinstance(last, dt.datetime)
        else "never"
    )
    flag = "  ! overdue: run `sync.cli backup`" if info["stale"] else ""
    typer.echo(f"\nLast backup: {when} ({info['count']} kept){flag}")


def _print_result(r: SyncResult) -> None:
    if r.skipped:
        typer.echo(f"item {r.item_id}: skipped (revoked or other environment)")
        return
    status = "OK" if r.error is None else f"FAILED ({r.error})"
    line = (
        f"item {r.item_id}: {status}  +{r.added} new, ~{r.modified} changed, "
        f"-{r.removed} removed, {r.snapshots} balances"
    )
    if r.balance_error:
        line += f"  [{r.balance_error}]"
    if r.update_status and r.update_status != "HISTORICAL_UPDATE_COMPLETE":
        line += f"  (Plaid still loading history: {r.update_status})"
    inv = r.investments
    if inv is not None and inv.not_ready:
        line += "  (Plaid still loading investments; the next sync gets them)"
    elif inv is not None:
        line += (
            f"  investments: {inv.holdings} positions, "
            f"+{inv.transactions_added} new / ~{inv.transactions_updated} rechecked activity"
        )
    typer.echo(line)


@app.command("sync")
def sync_cmd(
    item: int | None = typer.Option(None, "--item", help="Sync only this item id."),
    balances: bool = typer.Option(True, "--balances/--no-balances", help="Snapshot balances."),
) -> None:
    """Pull new transactions and today's balances from Plaid."""
    env = get_settings().plaid_env
    plaid = _client(env)
    _ready_db()
    factory = make_session_factory(get_engine())
    if item is not None:
        results = [sync_item(factory, plaid, env, item, balances=balances, hooks=HOOKS)]
    else:
        results = sync_all(factory, plaid, env, balances=balances, hooks=HOOKS)
    if not results:
        typer.echo("No linked items to sync.")
    for r in results:
        _print_result(r)
    if results:
        _reconcile(factory)
        _detect(factory)
    if any(r.error for r in results):
        raise typer.Exit(code=1)


@app.command("daemon")
def daemon(
    minutes: float = typer.Option(DEFAULT_INTERVAL_MINUTES, min=1, help="Minutes between syncs."),
) -> None:
    """Sync now and then every few minutes until stopped (Ctrl+C)."""
    env = get_settings().plaid_env
    plaid = _client(env)
    _ready_db()
    factory = make_session_factory(get_engine())

    lock = threading.Lock()  # jobs that write the database never overlap

    def job() -> None:
        with lock:
            typer.echo(f"[{now_local().isoformat(timespec='seconds')}] sync starting")
            for r in sync_all(factory, plaid, env, hooks=HOOKS):
                _print_result(r)
            _reconcile(factory)
            _detect(factory)

    def rules_job() -> None:
        with lock, factory() as session:
            handled = run_requested(session, dt.datetime.now(dt.UTC))
            session.commit()
        if handled:
            typer.echo(f"[{now_local().isoformat(timespec='seconds')}] ledger rules re-run")

    scheduler = build_scheduler(job, minutes)
    add_interval_job(scheduler, rules_job, RULES_JOB_ID, minutes=1)
    db_file = backups_q.sqlite_file(get_settings().database_url)
    if db_file is not None:

        def backup_job() -> None:
            with lock:
                _backup_now(db_file, quiet=True)

        due = backup.is_due(db_file, dt.datetime.now(dt.UTC), max_age=BACKUP_CATCH_UP)
        add_backup_job(scheduler, backup_job, run_now=due)

    typer.echo(f"Syncing {env.value} every {minutes:g} min. Press Ctrl+C to stop.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        typer.echo("Stopped.")


def _backup_now(db_file: Path, *, quiet: bool = False) -> bool:
    """Make today's backup; print the outcome. False if it failed."""
    try:
        report = backup.run_backup(db_file, now_local().date())
    except backup.BackupError as exc:
        typer.echo(f"[{now_local().isoformat(timespec='seconds')}] backup FAILED: {exc}", err=True)
        return False
    if not quiet or report.pruned:
        typer.echo(
            f"Backup: {report.path} ({report.tables} tables, {report.rows} rows, restore check ok"
            + (f", {len(report.pruned)} old backup(s) removed" if report.pruned else "")
            + ")"
        )
    else:
        typer.echo(f"[{now_local().isoformat(timespec='seconds')}] backup ok: {report.path.name}")
    return True


def _db_file_or_exit() -> Path:
    db_file = backups_q.sqlite_file(get_settings().database_url)
    if db_file is None:
        typer.echo("Backups only support a SQLite database file.", err=True)
        raise typer.Exit(code=1)
    return db_file


@backup_app.callback()
def backup_cmd(ctx: typer.Context) -> None:
    """Back up the database now (the daemon also does it every night at 03:00)."""
    if ctx.invoked_subcommand is not None:
        return
    _ready_db()
    if not _backup_now(_db_file_or_exit()):
        raise typer.Exit(code=1)


@backup_app.command("list")
def backup_list() -> None:
    """List the nightly backups, newest first."""
    db_file = _db_file_or_exit()
    found = backups_q.list_nightly(db_file)
    if not found:
        typer.echo(f"No backups yet in {backups_q.backup_dir(db_file)}.")
        return
    typer.echo(f"{len(found)} backup(s) in {backups_q.backup_dir(db_file)}:")
    for b in found:
        typer.echo(f"  {b.day.isoformat()}  {b.size_bytes / 1_048_576:6.1f} MB  {b.path.name}")


def _reconcile(factory: Any, *, quiet: bool = True) -> reconcile.ReconcileReport:
    """Run the balance reconciliation and ledger invariants; store alerts."""
    with factory() as session:
        report = reconcile.reconcile_all(session, now_local().date(), dt.datetime.now(dt.UTC))
        session.commit()
    drift = [r for r in report.results if r.status == "drift"]
    if drift or report.invariant_problems or not quiet:
        typer.echo(
            f"Reconcile: {len(drift)} account(s) with unexplained balance changes, "
            f"{len(report.invariant_problems)} ledger problem(s)"
            f" (+{report.opened} alerts opened, {report.closed} closed)."
        )
    return report


@app.command("reconcile")
def reconcile_cmd() -> None:
    """Check each account's transactions against its balance change, plus ledger invariants."""
    _ready_db()
    factory = make_session_factory(get_engine())
    report = _reconcile(factory, quiet=False)
    with factory() as session:
        names = {a.id: a.display_name or a.name for a in session.scalars(select(Account))}
    for r in report.results:
        name = names.get(r.account_id, "?")[:28]
        if r.status in ("ok", "drift"):
            typer.echo(
                f"  {r.account_id:>3}  {name:<28} {r.status.upper():<5} {r.start} → {r.end}  "
                f"balance {r.balance_change_cents / 100:>+11,.2f}  "
                f"txns {r.txn_change_cents / 100:>+11,.2f}  "
                f"diff {r.drift_cents / 100:>+9,.2f}"
            )
        else:
            label = (
                "not enough balance history yet"
                if r.status == "not_enough_history"
                else ("not checked (investment account)")
            )
            typer.echo(f"  {r.account_id:>3}  {name:<28} {label}")
    for p in report.invariant_problems:
        typer.echo(f"INVARIANT VIOLATION: {p}", err=True)
    if report.invariant_problems or any(r.status == "drift" for r in report.results):
        raise typer.Exit(code=1)


@accounts_app.command("list")
def accounts_list() -> None:
    """Every account: id, the name shown everywhere, and Plaid's own name."""
    _ready_db()
    with make_session_factory(get_engine())() as session:
        rows = session.execute(
            select(Account, Institution.name)
            .join(Item, Item.id == Account.item_id)
            .join(Institution, Institution.id == Item.institution_id)
            .order_by(Account.id)
        ).all()
    if not rows:
        typer.echo("No accounts yet.")
        return
    typer.echo(f"{'ID':>3}  {'INSTITUTION':<20} {'SHOWN AS':<28} {'TYPE':<11} MASK  PLAID NAME")
    for acct, inst in rows:
        shown = acct.display_name or acct.name
        plaid_name = acct.name if acct.display_name else "(same)"
        hidden = "  [hidden]" if acct.is_hidden else ""
        typer.echo(
            f"{acct.id:>3}  {inst[:20]:<20} {shown[:28]:<28} {acct.type:<11} "
            f"{acct.mask or '':<4}  {plaid_name}{hidden}"
        )


def _clean_display_name(value: str) -> str:
    name = " ".join(value.split())  # also drops tabs/newlines
    if not name:
        raise typer.BadParameter("name can't be empty (use --clear to go back to Plaid's name)")
    if len(name) > DISPLAY_NAME_MAX:
        raise typer.BadParameter(f"name is longer than {DISPLAY_NAME_MAX} characters")
    if any(not ch.isprintable() for ch in name):
        raise typer.BadParameter("name has control characters")
    return name


@accounts_app.command("rename")
def accounts_rename(
    account_id: int = typer.Argument(..., help="Account id from `accounts list`."),
    name: str | None = typer.Argument(None, help='New name, e.g. "Venmo".'),
    clear: bool = typer.Option(False, "--clear", help="Go back to Plaid's name."),
) -> None:
    """Show an account under your own name (Claude, reconcile, every tool).

    Plaid's name is kept; syncing never overwrites your name.
    """
    if clear == (name is not None):
        raise typer.BadParameter("give a new name, or --clear (not both)")
    new = None if clear else _clean_display_name(name or "")
    _ready_db()
    with make_session_factory(get_engine())() as session:
        acct = session.get(Account, account_id)
        if acct is None:
            typer.echo(f"No account {account_id}. See `sync.cli accounts list`.", err=True)
            raise typer.Exit(code=1)
        old = acct.display_name or acct.name
        acct.display_name = new
        session.commit()
        typer.echo(f"Account {account_id}: {old!r} → {(new or acct.name)!r}")


transfers_app = typer.Typer(
    invoke_without_command=True, help="Transfer matching, and your decisions about it."
)
app.add_typer(transfers_app, name="transfers")


@transfers_app.callback()
def transfers(
    ctx: typer.Context,
    show_unconfirmed: bool = typer.Option(
        False, "--show-unconfirmed", help="List low-confidence transfers for review."
    ),
) -> None:
    """Re-run ledger rules over the whole ledger and list transfer results."""
    if ctx.invoked_subcommand is not None:
        return
    _ready_db()
    with make_session_factory(get_engine())() as session:
        result = apply_ledger_rules(session)
        problems = check_invariants(session)
        session.commit()
        summary = result.transfers
        _print_transfers(result)
        if show_unconfirmed and summary.unconfirmed:
            rows = session.execute(
                select(
                    Transaction.date, Transaction.amount_cents, Transaction.raw_name, Account.name
                )
                .join(TransferLink, TransferLink.out_txn_id == Transaction.id)
                .join(Account, Account.id == Transaction.account_id)
                .where(TransferLink.confidence == "low")
                .order_by(Transaction.date.desc())
            ).all()
            for day, cents, raw, acct in rows:
                direction = "in " if cents < 0 else "out"
                typer.echo(
                    f"  {day}  {abs(cents) / 100:>10,.2f} {direction}  {acct[:18]:<18}  "
                    f"{(raw or '')[:50]}"
                )
    _report_invariants(problems)


def _side_line(side: transfers_q.Side) -> str:
    direction = "in " if side.amount_cents < 0 else "out"
    acct = str(side.account) if side.account else "?"
    return (
        f"#{side.txn_id:<6} {side.date}  {abs(side.amount_cents) / 100:>10,.2f} {direction}  "
        f"{acct[:30]:<30}  {(side.text or '')[:40]}"
    )


@transfers_app.command("review")
def transfers_review(limit: int = typer.Option(50, min=1, max=500)) -> None:
    """What the matcher isn't sure of: one-sided transfers and possible pairs."""
    _ready_db()
    with make_session_factory(get_engine())() as session:
        queue = transfers_q.review_queue(session, now_local().date(), limit)
    if not queue.items:
        typer.echo("Nothing to review.")
        return
    typer.echo(
        f"{queue.total} to review ({', '.join(f'{n} {k}' for k, n in queue.counts.items())}):"
    )
    for item in queue.items:
        head = f"link {item.link_id}" if item.link_id else "possible pair"
        typer.echo(f"\n[{item.kind}] {head}: {item.explanation}")
        typer.echo(f"  {_side_line(item.out)}")
        if item.in_:
            typer.echo(f"  {_side_line(item.in_)}")
    typer.echo(
        "\nDecide with: transfers confirm LINK_ID | transfers not-transfer TXN [TXN] | "
        "transfers pair OUT_TXN IN_TXN | transfers undo TXN"
    )


def _decide(apply: Any) -> None:
    """Make a decision, then re-run the rules so kinds follow at once."""
    _ready_db()
    with make_session_factory(get_engine())() as session:
        try:
            decision = apply(session)
        except transfer_decisions.DecisionError as exc:
            typer.echo(f"Can't do that: {exc}.", err=True)
            raise typer.Exit(code=1) from None
        apply_ledger_rules(session)
        problems = check_invariants(session)
        session.commit()
    ids = ", ".join(f"#{i}" for i in decision.txn_ids)
    typer.echo(f"{decision.action.replace('_', ' ')}: {ids}. Ledger rules re-run.")
    _report_invariants(problems)


@transfers_app.command("confirm")
def transfers_confirm(link_id: int) -> None:
    """Keep a transfer the matcher made (it won't be changed by later runs)."""
    _decide(lambda s: transfer_decisions.confirm(s, link_id, "owner", dt.datetime.now(dt.UTC)))


@transfers_app.command("not-transfer")
def transfers_not_transfer(txn_ids: list[int]) -> None:
    """These transactions aren't transfers: count them as spending or income."""
    _decide(lambda s: transfer_decisions.not_transfer(s, txn_ids, "owner", dt.datetime.now(dt.UTC)))


@transfers_app.command("pair")
def transfers_pair(out_txn: int, in_txn: int) -> None:
    """These two are one transfer between your accounts (money out, then money in)."""
    _decide(lambda s: transfer_decisions.pair(s, out_txn, in_txn, "owner", dt.datetime.now(dt.UTC)))


@transfers_app.command("undo")
def transfers_undo(txn_id: int) -> None:
    """Remove your decisions on a transaction; the rules decide again."""
    _decide(lambda s: transfer_decisions.undo(s, txn_id))


APPLE_CSV_ARG = typer.Argument(..., exists=True, dir_okay=False, help="Apple Card CSV export.")


@app.command("import-apple-card")
def import_apple_card(
    path: Path = APPLE_CSV_ARG,
    balance: str | None = typer.Option(
        None, "--balance", help="Current Apple Card balance in dollars (from Wallet), e.g. 312.40."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would change; save nothing."),
) -> None:
    """Import Apple Card transactions from Wallet's CSV export (Plaid can't reach Apple Card).

    Safe to repeat with overlapping files: rows already imported are left alone,
    and for the dates a file covers, rows missing from it are removed.
    """
    balance_cents = _dollars_to_cents(balance, "--balance")
    try:
        rows = apple_card_csv.read_file(path)
    except apple_card_csv.CsvFormatError as exc:
        typer.echo(f"Can't import: {exc}", err=True)
        raise typer.Exit(code=1) from None
    _ready_db()
    with make_session_factory(get_engine())() as session:
        result = apple_card_csv.import_rows(
            session,
            rows,
            env=get_settings().plaid_env,
            now=dt.datetime.now(dt.UTC),
            balance_cents=balance_cents,
            today=now_local().date(),
        )
        ledger = apply_ledger_rules(session)
        problems = check_invariants(session)
        if dry_run:
            session.rollback()
        else:
            session.commit()
    typer.echo(
        f"{'Would import' if dry_run else 'Imported'} {result.rows} rows "
        f"({result.first} to {result.last}): +{result.added} new, ~{result.updated} changed, "
        f"{result.unchanged} unchanged, -{result.removed} removed."
    )
    _print_transfers(ledger)
    if balance_cents is None:
        typer.echo(
            "No --balance given, so net worth doesn't include an Apple Card balance. "
            f"(All rows in this file add up to ${result.file_sum_cents / 100:,.2f}; that's the "
            "balance only if the file starts when the card was opened.)"
        )
    if dry_run:
        typer.echo("Dry run: nothing was saved.")
    else:
        _detect(make_session_factory(get_engine()))
    _report_invariants(problems)


def _print_transfers(result: LedgerSummary) -> None:
    t = result.transfers
    typer.echo(
        f"Transfer links: {dict(sorted(t.links_by_rule.items())) or 'none'} "
        f"(+{t.created} new, -{t.deleted} removed, "
        f"{t.reclassified} reclassified, {t.released} released)"
    )
    typer.echo(f"Unconfirmed (low confidence): {t.unconfirmed}")


def _report_invariants(problems: list[str]) -> None:
    if problems:
        for p in problems:
            typer.echo(f"INVARIANT VIOLATION: {p}", err=True)
        raise typer.Exit(code=1)
    typer.echo("Invariants OK.")


def _dollars_to_cents(value: str | None, flag: str) -> int | None:
    if value is None:
        return None
    try:
        cents = Decimal(value) * 100
    except InvalidOperation:
        raise typer.BadParameter(f"{flag} must be a dollar amount like 1500 or 12.50") from None
    if cents != cents.to_integral_value():
        raise typer.BadParameter(f"{flag} has more than two decimal places")
    return int(cents)


@rules_app.command("list")
def rules_list() -> None:
    """Show category rules in precedence order (lowest priority wins)."""
    _ready_db()
    with make_session_factory(get_engine())() as session:
        rows = session.scalars(
            select(CategoryRule).order_by(CategoryRule.priority, CategoryRule.id)
        ).all()
        for r in rows:
            conds = [
                f"merchant~{r.match_merchant!r}" if r.match_merchant else "",
                f"pfc={r.match_pfc}" if r.match_pfc else "",
                f"account={r.match_account_id}" if r.match_account_id else "",
                f">=${r.min_cents / 100:.2f}" if r.min_cents is not None else "",
                f"<=${r.max_cents / 100:.2f}" if r.max_cents is not None else "",
            ]
            state = "" if r.enabled else "  [disabled]"
            typer.echo(
                f"  #{r.id:<3} p{r.priority:<4} {r.bucket:<15} "
                f"{' '.join(c for c in conds if c)}{state}"
            )


@rules_app.command("add")
def rules_add(
    bucket: str = typer.Option(..., help=f"One of: {', '.join(RULE_BUCKETS)}"),
    merchant: str | None = typer.Option(None, help="Case-insensitive text in the description."),
    pfc: str | None = typer.Option(None, help="Plaid category, primary or detailed."),
    account: int | None = typer.Option(None, help="Account id (see `items`)."),
    min_amount: str | None = typer.Option(None, "--min", help="Minimum amount in dollars."),
    max_amount: str | None = typer.Option(None, "--max", help="Maximum amount in dollars."),
    priority: int = typer.Option(10, help="Lower wins. Defaults sit at 100+."),
    note: str | None = typer.Option(None, help="Why this rule exists."),
) -> None:
    """Add a category rule, then re-run the ledger rules (applies once categories are on)."""
    min_cents = _dollars_to_cents(min_amount, "--min")
    max_cents = _dollars_to_cents(max_amount, "--max")
    try:
        validate_rule(bucket, merchant, pfc, account, min_cents, max_cents)
    except InvalidRuleError as exc:
        raise typer.BadParameter(str(exc)) from None
    _ready_db()
    with make_session_factory(get_engine())() as session:
        if account is not None and session.get(Account, account) is None:
            raise typer.BadParameter(f"no account {account}")
        rule = CategoryRule(
            priority=priority,
            bucket=bucket,
            match_merchant=merchant,
            match_pfc=pfc,
            match_account_id=account,
            min_cents=min_cents,
            max_cents=max_cents,
            note=note,
        )
        session.add(rule)
        session.flush()
        result = apply_ledger_rules(session)
        session.commit()
        if get_settings().enable_categories:
            typer.echo(
                f"Added rule #{rule.id}; it now matches "
                f"{result.categories.by_rule.get(rule.id, 0)} transactions."
            )
        else:
            typer.echo(
                f"Saved rule #{rule.id}. Categories are off (ENABLE_CATEGORIES=0), "
                "so it takes effect when you turn them on."
            )


def _set_enabled(rule_id: int, enabled: bool) -> None:
    _ready_db()
    with make_session_factory(get_engine())() as session:
        rule = session.get(CategoryRule, rule_id)
        if rule is None:
            raise typer.BadParameter(f"no rule {rule_id}")
        rule.enabled = enabled
        session.flush()
        apply_ledger_rules(session)
        session.commit()
    typer.echo(f"Rule #{rule_id} {'enabled' if enabled else 'disabled'}; ledger updated.")


@rules_app.command("disable")
def rules_disable(rule_id: int) -> None:
    """Disable a rule (kept for history) and re-run the ledger rules."""
    _set_enabled(rule_id, False)


@rules_app.command("enable")
def rules_enable(rule_id: int) -> None:
    """Re-enable a rule and re-run the ledger rules."""
    _set_enabled(rule_id, True)


@rules_app.command("apply")
def rules_apply() -> None:
    """Re-run transfers and categories over the whole ledger; show bucket counts."""
    _ready_db()
    with make_session_factory(get_engine())() as session:
        result = apply_ledger_rules(session)
        problems = check_invariants(session)
        session.commit()
    _print_transfers(result)
    c = result.categories
    if get_settings().enable_categories:
        typer.echo(f"Categorized: {c.changed} changed")
        for bucket, n in sorted(c.by_bucket.items(), key=lambda kv: -kv[1]):
            typer.echo(f"  {bucket:<16} {n}")
    else:
        typer.echo(f"Categories off: spend/income/refund set, {c.changed} changed")
    _report_invariants(problems)


REPO_ROOT = Path(__file__).resolve().parents[1]


def _launchctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed binary, arguments built here
        ["/bin/launchctl", *args], capture_output=True, text=True, check=False
    )


@app.command()
def audit(
    limit: int = typer.Option(20, min=1, max=500, help="How many recent calls to show."),
    errors: bool = typer.Option(False, "--errors", help="Only calls that failed."),
) -> None:
    """Recent MCP tool calls from the append-only audit log (newest first)."""
    _ready_db()
    zone = get_settings().zone
    query = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if errors:
        query = query.where(AuditLog.outcome == "error")
    with make_session_factory(get_engine(read_only=True))() as session:
        rows = list(session.scalars(query))
    if not rows:
        typer.echo("No tool calls recorded yet.")
        return
    typer.echo(f"{'WHEN':<16} {'CALLER':<28} {'TOOL':<22} {'ROWS':>5} {'MS':>6}  RESULT")
    for r in rows:
        when = r.ts.astimezone(zone).strftime("%Y-%m-%d %H:%M")
        rows_txt = "-" if r.row_count is None else str(r.row_count)
        result = "ok" if r.outcome == "ok" else f"ERROR {r.error or ''}"
        who = r.caller[:28]
        typer.echo(f"{when:<16} {who:<28} {r.tool:<22} {rows_txt:>5} {r.duration_ms:>6}  {result}")
        if r.args_json not in ("{}", ""):
            typer.echo(f"{'':<16} args {r.args_json[:110]}")


REVOKE_PHRASE = "revoke all"


@app.command("revoke-all")
def revoke_all(
    yes_really: bool = typer.Option(
        False, "--yes-really", help="Actually revoke. Without it, only lists what would happen."
    ),
) -> None:
    """INCIDENT ONLY: permanently disconnect every bank from Plaid (docs/runbook.md).

    Revokes each Item's access token at Plaid, deletes it from the secret store and
    marks the Item revoked. Your synced history stays in the database. This
    can't be undone: each bank must be linked again from scratch, and on the
    Trial plan revoked Items still count against the 10-Item cap.
    """
    env = get_settings().plaid_env
    _ready_db()
    factory = make_session_factory(get_engine())
    with factory() as session:
        targets = [
            (item.id, name)
            for item, name in session.execute(
                select(Item, Institution.name)
                .join(Institution, Institution.id == Item.institution_id)
                .where(
                    Item.status != "revoked", Item.plaid_env == env.value, Item.source == "plaid"
                )
                .order_by(Item.id)
            )
        ]
    if not targets:
        typer.echo(f"No active {env.value} Items to revoke.")
        return
    typer.echo(f"{env.value} Items that would be permanently disconnected from Plaid:")
    for item_id, name in targets:
        typer.echo(f"  {item_id:>3}  {name}")
    if not yes_really:
        typer.echo("\nDry run: nothing changed. To revoke, run again with --yes-really.")
        return
    typer.echo("\nThis can't be undone, and revoked Items keep counting against the Trial cap.")
    if typer.prompt(f'Type "{REVOKE_PHRASE}" to continue', default="") != REVOKE_PHRASE:
        typer.echo("Cancelled: nothing changed.")
        raise typer.Exit(code=1)
    client = _client(env)
    failed = 0
    for item_id, name in targets:
        try:
            client.remove_item(secrets.get_access_token(item_id, env))
            outcome = "revoked at Plaid"
        except secrets.MissingSecretError:
            outcome = "no token stored (nothing to revoke at Plaid)"
        except PlaidError as exc:
            if exc.error_code not in ("ITEM_NOT_FOUND", "INVALID_ACCESS_TOKEN"):
                failed += 1
                typer.echo(f"  {item_id:>3}  {name}: FAILED ({exc.error_code}); left as is")
                continue
            outcome = f"already gone at Plaid ({exc.error_code})"
        secrets.delete_access_token(item_id, env)
        with factory() as session:
            item = session.get(Item, item_id)
            if item is not None:
                item.status = "revoked"
                session.commit()
        typer.echo(f"  {item_id:>3}  {name}: {outcome}; token deleted; marked revoked")
    if failed:
        typer.echo(f"{failed} Item(s) failed. Retry, or remove them in the Plaid dashboard.")
        raise typer.Exit(code=1)


RESET_PHRASE = "reset data"


@app.command("reset-data")
def reset_data_cmd(
    yes_really: bool = typer.Option(
        False, "--yes-really", help="Actually wipe. Without it, only shows what would be deleted."
    ),
) -> None:
    """Start the data over but keep every bank connection (docs/runbook.md).

    Deletes transactions, balances, investments, sync history, alerts,
    obligations, profile facts and category rules, and clears each Item's sync
    cursor; the next `sync` downloads everything Plaid has again. Banks, Items,
    accounts, stored access tokens and the audit log stay: nothing changes at Plaid
    and no Trial slot is used. A backup copy is made first. Lost for good:
    daily balance history and CSV imports (re-import Apple Card).
    """
    _ready_db()
    engine = get_engine()
    factory = make_session_factory(engine)
    with factory() as session:
        counts = reset.row_counts(session)
        items = session.scalar(select(func.count()).select_from(Item)) or 0
        accounts = session.scalar(select(func.count()).select_from(Account)) or 0
    typer.echo("Would delete:")
    for table, n in counts.items():
        typer.echo(f"  {table:<18} {n:>8,}")
    typer.echo(
        f"Kept: {items} bank connection(s), {accounts} account(s), their stored access tokens, "
        "and the audit log."
    )
    if not yes_really:
        typer.echo("\nDry run: nothing changed. To wipe, run again with --yes-really.")
        return
    label = launchd.LABELS["sync"]
    if _launchctl("print", f"gui/{os.getuid()}/{label}").returncode == 0:
        typer.echo(
            "\nThe scheduled sync job is running. Stop it first, then reinstall it after:\n"
            "  uv run python -m sync.cli launchd uninstall sync",
            err=True,
        )
        raise typer.Exit(code=1)
    db_name = engine.url.database
    if engine.url.get_backend_name() != "sqlite" or not db_name:
        typer.echo("reset-data only supports a SQLite database file.", err=True)
        raise typer.Exit(code=1)
    db_file = Path(db_name).resolve()
    typer.echo(
        "\nThis deletes the data above. Balance history and CSV imports can't be "
        "downloaded again (a backup is made first)."
    )
    if typer.prompt(f'Type "{RESET_PHRASE}" to continue', default="") != RESET_PHRASE:
        typer.echo("Cancelled: nothing changed.")
        raise typer.Exit(code=1)
    copy = reset.backup(db_file, db_file.parent / "backups", now_local())
    typer.echo(f"Backup: {copy}")
    with factory() as session:
        reset.reset_data(session)
        session.commit()
    typer.echo(
        "Done. Next:\n"
        "  uv run python -m sync.cli sync                     # downloads everything again\n"
        "  uv run python -m sync.cli launchd install sync     # restart the scheduled sync\n"
        "Re-import Apple Card with import-apple-card if you use it. To undo, stop the jobs "
        f"and copy the backup over {db_file.name}."
    )


SERVICES_ARG = typer.Argument(None, help="Which jobs: sync, mcp, tunnel, web (default: all four).")


def _services(names: list[str] | None) -> list[str]:
    chosen = names or list(launchd.SERVICES)
    unknown = [n for n in chosen if n not in launchd.SERVICES]
    if unknown:
        typer.echo(
            f"Unknown job(s): {', '.join(unknown)}. Choose from: {', '.join(launchd.SERVICES)}.",
            err=True,
        )
        raise typer.Exit(code=2)
    return [s for s in launchd.SERVICES if s in chosen]  # always sync, mcp, tunnel, web order


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


STOP_WAIT_SECONDS = 15.0


def _stop_and_wait(domain: str, label: str, *, port: int | None = None) -> None:
    """Stop an older copy of the job and wait until it has really gone.

    ``launchctl bootout`` returns before the process exits; starting the new
    copy too early fails ("Bootstrap failed: 5") or finds the port still busy.
    """
    if _launchctl("print", f"{domain}/{label}").returncode != 0:
        return  # not loaded: nothing to stop
    _launchctl("bootout", f"{domain}/{label}")
    deadline = time.monotonic() + STOP_WAIT_SECONDS
    while time.monotonic() < deadline:
        loaded = _launchctl("print", f"{domain}/{label}").returncode == 0
        if not loaded and not (port and _port_in_use(port)):
            return
        time.sleep(0.25)


def _install_one(service: str, domain: str) -> bool:
    label = launchd.LABELS[service]
    try:
        plist = launchd.build_plist(get_settings(), REPO_ROOT, service=service)
    except ValueError as exc:
        typer.echo(f"{service}: not installed: {exc}", err=True)
        return False
    port = launchd.PORTS.get(service)
    _stop_and_wait(domain, label, port=port)
    if port is not None and _port_in_use(port):
        typer.echo(
            f"{service}: not installed: something is already using 127.0.0.1:{port} "
            "(a Terminal tab running the server?). Stop it (Ctrl+C), then run this again.",
            err=True,
        )
        return False
    try:
        path = launchd.write_agent(plist)
    except PermissionError:
        folder = launchd.agent_path().parent
        typer.echo(
            f"{service}: not installed: can't write to {folder} (it's probably owned by root).\n"
            f"Give it back to your user, then run this again:\n"
            f"  sudo chown {getpass.getuser()}:staff {folder}",
            err=True,
        )
        return False
    result = _launchctl("bootstrap", domain, str(path))
    if result.returncode != 0:
        typer.echo(f"{service}: launchctl bootstrap failed: {result.stderr.strip()}", err=True)
        return False
    typer.echo(f"{service}: installed and started. Log: {launchd.log_path(service=service)}")
    return True


@launchd_app.command("install")
def launchd_install(
    services: list[str] | None = SERVICES_ARG,
) -> None:
    """Install and start background jobs that run at login (production only)."""
    domain = f"gui/{os.getuid()}"
    results = [_install_one(s, domain) for s in _services(services)]
    if not all(results):
        raise typer.Exit(code=1)


@launchd_app.command("uninstall")
def launchd_uninstall(
    services: list[str] | None = SERVICES_ARG,
) -> None:
    """Stop background jobs and remove them. `uninstall tunnel` takes /mcp offline."""
    for service in _services(services):
        _launchctl("bootout", f"gui/{os.getuid()}/{launchd.LABELS[service]}")
        path = launchd.agent_path(service=service)
        if path.exists():
            path.unlink()
        typer.echo(f"{service}: stopped and removed.")


@launchd_app.command("status")
def launchd_status(
    services: list[str] | None = SERVICES_ARG,
    lines: int = typer.Option(3, min=0, max=200, help="Log lines to show per job."),
) -> None:
    """Show whether each background job is running, with its last log lines."""
    for service in _services(services):
        result = _launchctl("print", f"gui/{os.getuid()}/{launchd.LABELS[service]}")
        if result.returncode != 0:
            typer.echo(f"{service}: not loaded")
        else:
            state = next(
                (ln.strip() for ln in result.stdout.splitlines() if ln.strip().startswith("state")),
                "state = ?",
            )
            typer.echo(f"{service}: loaded ({state})")
        log = launchd.log_path(service=service)
        if lines and log.exists():
            for line in log.read_text(errors="replace").splitlines()[-lines:]:
                typer.echo(f"    {line}")


# --- profile facts (CLAUDE.md §8.4) -------------------------------------------------


def _fact_line(f: ProfileFact) -> str:
    zone = get_settings().zone
    when = f" on {f.event_date}" if f.event_date else ""
    expires = f"expires {f.expires_at.astimezone(zone):%Y-%m-%d}" if f.expires_at else ""
    by_claude = ", APPROVED BY CLAUDE" if f.approved_by == "claude" else ""
    return (
        f"#{f.id} [{f.status}] {f.topic}/{f.subject}{when}: {f.fact}"
        f"  ({f.proposed_by}, {f.confidence}{', ' + expires if expires else ''}{by_claude})"
    )


def _fact_error(exc: profile.FactError) -> typer.Exit:
    typer.echo(f"Error: {exc}", err=True)
    return typer.Exit(code=1)


@facts_app.command("review")
def facts_review() -> None:
    """Approve, reword or reject what Claude proposed. Nothing is used until approved."""
    _ready_db()
    with make_session_factory(get_engine())() as session:
        pending = list(
            session.scalars(
                select(ProfileFact).where(ProfileFact.status == "pending").order_by(ProfileFact.id)
            )
        )
        if not pending:
            typer.echo("Nothing to review.")
            return
        typer.echo(f"{len(pending)} proposed fact(s). Claude wrote these; check the wording.\n")
        for fact in pending:
            typer.echo(_fact_line(fact))
            if fact.source_conversation:
                typer.echo(f"   source: {fact.source_conversation}")
            choice = (
                typer.prompt(
                    "   [a]pprove / [e]dit then approve / [r]eject / [s]kip / [q]uit",
                    default="s",
                )
                .strip()
                .lower()[:1]
            )
            now = now_local()
            try:
                if choice == "q":
                    break
                if choice == "a":
                    replaced = profile.approve(session, fact.id, now)
                elif choice == "e":
                    text = typer.prompt("   new wording", default=fact.fact)
                    replaced = profile.approve(session, fact.id, now, new_text=text)
                elif choice == "r":
                    profile.reject(session, fact.id, now)
                    replaced = []
                else:
                    continue
            except profile.FactError as exc:
                session.rollback()
                typer.echo(f"   not changed: {exc}", err=True)
                continue
            session.commit()
            typer.echo(f"   → {fact.status}")
            for old in replaced:
                typer.echo(f"   replaces #{old.id}: {old.fact}")


@facts_app.command("list")
def facts_list(
    show_all: bool = typer.Option(False, "--all", help="Include rejected/superseded/expired."),
    topic: str | None = typer.Option(None, help=f"One of: {', '.join(FACT_TOPICS)}."),
) -> None:
    """Approved facts (what Claude uses) and pending proposals."""
    _ready_db()
    now = now_local()
    with make_session_factory(get_engine())() as session:
        query = select(ProfileFact).order_by(ProfileFact.topic, ProfileFact.subject, ProfileFact.id)
        if topic:
            query = query.where(ProfileFact.topic == topic)
        rows = list(session.scalars(query))
    shown = 0
    for f in rows:
        expired = f.status == "active" and profile.is_expired(f, now)
        if not show_all and (f.status not in ("active", "pending") or expired):
            continue
        typer.echo(_fact_line(f) + ("  EXPIRED (renew to use it)" if expired else ""))
        shown += 1
    if not shown:
        typer.echo("No facts yet." if not rows else "No current facts (try --all).")


@facts_app.command("add")
def facts_add(
    topic: str = typer.Argument(..., help=f"One of: {', '.join(FACT_TOPICS)}."),
    subject: str = typer.Argument(..., help="Short key, e.g. rent, paycheck, safety_floor."),
    fact: str = typer.Argument(..., help='e.g. "Rent is $1,850 due on the 1st."'),
    on: str | None = typer.Option(None, "--on", help="Date (YYYY-MM-DD); planned_expenses."),
    expires: str | None = typer.Option(None, help="Expiry date (YYYY-MM-DD)."),
) -> None:
    """Add a fact yourself. It's active at once and replaces the same topic+subject."""
    event = _parse_day(on, "--on")
    until = _parse_day(expires, "--expires")
    _ready_db()
    with make_session_factory(get_engine())() as session:
        try:
            row = profile.add_owner_fact(
                session,
                topic=topic,
                subject=subject,
                fact=fact,
                now=now_local(),
                zone=get_settings().zone,
                event_date=event,
                expires_on=until,
            )
        except profile.FactError as exc:
            raise _fact_error(exc) from None
        session.commit()
        typer.echo(_fact_line(row))


@facts_app.command("reject")
def facts_reject(fact_id: int) -> None:
    """Stop using a fact (or turn down a proposal)."""
    _ready_db()
    with make_session_factory(get_engine())() as session:
        try:
            row = profile.reject(session, fact_id, now_local())
        except profile.FactError as exc:
            raise _fact_error(exc) from None
        session.commit()
        typer.echo(_fact_line(row))


@facts_app.command("renew")
def facts_renew(
    fact_id: int,
    days: int = typer.Option(profile.DEFAULT_LIFETIME.days, help="Days from today."),
) -> None:
    """Keep an approved fact in use longer (it stops being used when it expires)."""
    _ready_db()
    with make_session_factory(get_engine())() as session:
        try:
            row = profile.renew(session, fact_id, now_local(), days)
        except profile.FactError as exc:
            raise _fact_error(exc) from None
        session.commit()
        typer.echo(_fact_line(row))


def _parse_day(value: str | None, flag: str) -> dt.date | None:
    if value is None:
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise typer.BadParameter(f"{flag} must be a date like 2027-03-15") from None


# --- obligations (CLAUDE.md §6.4) ---------------------------------------------------

OBLIGATION_KIND_HELP = "rent, tuition, bill or income"


def _detect(factory: Any, *, quiet: bool = True) -> obligations.DetectReport:
    """Refresh detected bills, income and card payments after new data arrives."""
    with factory() as session:
        report = obligations.detect_obligations(
            session, now_local().date(), dt.datetime.now(dt.UTC)
        )
        session.commit()
    if report.added or report.stopped or not quiet:
        typer.echo(
            f"Obligations: {len(report.added)} new, {report.updated} refreshed, "
            f"{len(report.stopped)} no longer seen (see `obligations list`)."
        )
    return report


def _ob_name(ob: Obligation, refs: dict[int, upcoming_q.AccountRef]) -> str:
    if ob.label:
        return ob.label
    if ob.kind == "card_statement" and ob.account_id in refs:
        return f"Pay {refs[ob.account_id].name}"
    return ob.merchant or ob.kind


def _ob_schedule(ob: Obligation) -> str:
    if ob.rrule is None:
        return f"once on {ob.due_date}"
    return schedule.describe(schedule.parse(ob.rrule), ob.last_seen or ob.due_date)


def _money(cents: int) -> str:
    return f"{'+' if cents < 0 else '-'}${abs(cents) / 100:,.2f}"


@obligations_app.command("list")
def obligations_list(
    show_all: bool = typer.Option(False, "--all", help="Include ones turned off or stopped."),
) -> None:
    """Everything the forecast counts: id, what, amount, schedule, where it comes from."""
    _ready_db()
    with make_session_factory(get_engine())() as session:
        refs = upcoming_q.account_refs(session)
        query = select(Obligation).order_by(Obligation.kind, Obligation.id)
        if not show_all:
            query = query.where(Obligation.status == "active")
        rows = list(session.scalars(query))
    if not rows:
        typer.echo("None yet. Run a sync, `obligations detect`, or `obligations add`.")
        return
    typer.echo(f"{'ID':>3}  {'STATUS':<7} {'KIND':<14} {'WHAT':<26} {'AMOUNT':>11}  SCHEDULE")
    for ob in rows:
        basis = "" if ob.amount_basis == "owner" else " (est.)"
        acct = refs.get(ob.account_id) if ob.account_id else None
        typer.echo(
            f"{ob.id:>3}  {ob.status:<7} {ob.kind:<14} {_ob_name(ob, refs)[:26]:<26} "
            f"{_money(ob.amount_cents):>11}  {_ob_schedule(ob)}{basis}"
            f"{f'  [{acct.name}]' if acct else ''}"
            f"{'  (yours)' if ob.source == 'manual' else ''}"
        )


@obligations_app.command("upcoming")
def obligations_upcoming(days: int = typer.Option(45, help="How far ahead.")) -> None:
    """Dated list of what's due and what's coming in (what Claude sees)."""
    _ready_db()
    with make_session_factory(get_engine())() as session:
        up = upcoming_q.upcoming(session, now_local().date(), days)
        refs = upcoming_q.account_refs(session)
        for o in up.occurrences:
            late = "  LATE (not in the data yet)" if o.late else ""
            typer.echo(
                f"{o.date}  {_money(o.amount_cents):>11}  "
                f"{_ob_name(o.obligation, refs)[:30]:<30} #{o.obligation.id}{late}"
            )
        typer.echo(
            f"\nOut ${up.out_cents / 100:,.2f}, in ${up.in_cents / 100:,.2f} "
            f"from {up.start} to {up.end}."
        )
        nxt = up.next_income
        if nxt:
            typer.echo(
                f"Due on or before the next income ({nxt.date}): "
                f"${up.out_before_next_income_cents() / 100:,.2f}"
            )
        for ref, owed in up.unscheduled_cards:
            typer.echo(
                f"! {ref}: ${owed / 100:,.2f} owed, payment date unknown. "
                f"Set it: obligations card-due {ref.id} <day>"
            )


@obligations_app.command("detect")
def obligations_detect() -> None:
    """Look for bills, income and card payments now (also runs after every sync)."""
    _ready_db()
    _detect(make_session_factory(get_engine()), quiet=False)


def _ob_fail(exc: obligations_edit.ObligationError) -> typer.Exit:
    typer.echo(f"Can't do that: {exc}.", err=True)
    return typer.Exit(code=1)


@obligations_app.command("add")
def obligations_add(
    kind: str = typer.Argument(..., help=OBLIGATION_KIND_HELP),
    label: str = typer.Argument(..., help='Your name for it, e.g. "Spring tuition".'),
    amount: str = typer.Argument(..., help="Dollars, always positive, e.g. 4200."),
    on: str | None = typer.Option(None, "--on", help="Date (YYYY-MM-DD): once, or the first."),
    day: int | None = typer.Option(None, help="Repeats monthly on this day (-1 = last day)."),
    every_weeks: int | None = typer.Option(None, help="Repeats every N weeks from --on."),
    account: int | None = typer.Option(None, help="Account it's paid from / paid into."),
) -> None:
    """Add one yourself (tuition, a known bill, a new job's pay)."""
    cents = _dollars_to_cents(amount, "AMOUNT") or 0
    first = _parse_day(on, "--on")
    _ready_db()
    with make_session_factory(get_engine())() as session:
        try:
            rule = obligations_edit.rule_from(day, every_weeks)
            ob = obligations_edit.add(
                session, kind, label, cents, first=first, rule=rule, account_id=account
            ).obligation
        except obligations_edit.ObligationError as exc:
            raise _ob_fail(exc) from None
        session.commit()
        typer.echo(f"#{ob.id} {ob.label}: {_money(ob.amount_cents)}, {_ob_schedule(ob)}")


@obligations_app.command("card-due")
def obligations_card_due(
    account_id: int = typer.Argument(..., help="The credit card's account id."),
    day: int = typer.Argument(..., help="Day of the month it's paid (-1 = last day)."),
    pay_from: int | None = typer.Option(None, help="Bank account that pays it."),
) -> None:
    """Set when a card is paid (e.g. a new card with no payments yet).

    The amount stays the balance owed, refreshed after every sync.
    """
    _ready_db()
    with make_session_factory(get_engine())() as session:
        try:
            rule = obligations_edit.rule_from(day)
            assert rule is not None  # noqa: S101 (day is required)
            ob = obligations_edit.set_card_due(
                session, account_id, rule, pay_from=pay_from
            ).obligation
        except obligations_edit.ObligationError as exc:
            raise _ob_fail(exc) from None
        session.commit()
        card = session.get_one(Account, account_id)
        typer.echo(
            f"#{ob.id} {card.display_name or card.name}: {_ob_schedule(ob)}, "
            f"currently ${ob.amount_cents / 100:,.2f} owed"
        )


@obligations_app.command("set")
def obligations_set(
    obligation_id: int,
    amount: str | None = typer.Option(None, help="Dollars (positive). Stops auto-updates."),
    day: int | None = typer.Option(None, help="Monthly on this day (-1 = last day)."),
    label: str | None = typer.Option(None, help="Your name for it."),
    auto: bool = typer.Option(False, "--auto", help="Go back to detected amount and schedule."),
) -> None:
    """Correct a detected amount, day or name. Detection never overwrites your changes."""
    cents = _dollars_to_cents(amount, "--amount")
    _ready_db()
    factory = make_session_factory(get_engine())
    with factory() as session:
        try:
            obligations_edit.update(
                session,
                obligation_id,
                amount_cents=cents,
                rule=obligations_edit.rule_from(day),
                label=label,
                auto=auto,
            )
        except obligations_edit.ObligationError as exc:
            raise _ob_fail(exc) from None
        session.commit()
    if auto:
        _detect(factory)
    with factory() as session:
        ob = session.get_one(Obligation, obligation_id)
        typer.echo(f"#{ob.id}: {_money(ob.amount_cents)}, {_ob_schedule(ob)}")


def _set_status(obligation_id: int, *, on: bool) -> None:
    _ready_db()
    with make_session_factory(get_engine())() as session:
        try:
            ob = obligations_edit.set_status(session, obligation_id, on=on).obligation
        except obligations_edit.ObligationError as exc:
            raise _ob_fail(exc) from None
        session.commit()
        typer.echo(f"#{ob.id} is now {ob.status}.")


@obligations_app.command("off")
def obligations_off(obligation_id: int) -> None:
    """Stop counting one (wrongly detected, or it ended). Detection won't turn it back on."""
    _set_status(obligation_id, on=False)


@obligations_app.command("on")
def obligations_on(obligation_id: int) -> None:
    """Count one again."""
    _set_status(obligation_id, on=True)


@app.command("forecast")
def forecast_cmd(
    days: int = typer.Option(60, help="How far ahead (max 120)."),
    buy: str | None = typer.Option(None, help="Test a purchase of this many dollars."),
    on: str | None = typer.Option(None, "--on", help="Purchase date (YYYY-MM-DD); default today."),
) -> None:
    """Can I afford it? Cash day by day, the low point, and the safety floor (what Claude sees)."""
    if not 1 <= days <= 120:
        raise typer.BadParameter("--days must be 1-120")
    purchase = _dollars_to_cents(buy, "--buy")
    when = _parse_day(on, "--on")
    if when is not None and purchase is None:
        raise typer.BadParameter("--on needs --buy")
    _ready_db()
    with make_session_factory(get_engine())() as session:
        f = forecast_q.forecast(
            session, now_local(), days, purchase_cents=purchase, purchase_date=when
        )
    typer.echo(f"Cash now: ${f.cash_now_cents / 100:,.2f}")
    for ref, cents, day in f.cash_accounts:
        typer.echo(f"  {ref}: ${cents / 100:,.2f} (as of {day})")
    sp = f.spending
    typer.echo(
        f"Everyday spending: ${sp.per_day_cents / 100:,.2f}/day "
        f"(average over {sp.window_days} days to {sp.end})"
    )
    typer.echo(f"Safety floor: ${f.floor_cents / 100:,.2f} ({f.floor_source})\n")
    for e in f.events:
        note = f"  ({e.note})" if e.note else ""
        what = (e.payee or e.what)[:40]
        typer.echo(f"{e.date}  {_money(e.amount_cents):>11}  {what:<40} {e.source}{note}")
    low_day, low = f.lowest
    typer.echo(
        f"\nLowest: ${low / 100:,.2f} on {low_day}. "
        f"End ({f.end}): ${f.series[-1][1] / 100:,.2f}. "
        f"Could spend today and stay above the floor: "
        f"${max(f.spendable_on(f.start), 0) / 100:,.2f}"
    )
    if f.purchase is not None:
        p_day, p_low = f.lowest_with_purchase()
        verdict = "YES" if p_low >= f.floor_cents else "NO"
        typer.echo(
            f"\n{verdict}: ${f.purchase.amount_cents / 100:,.2f} on {f.purchase.date} leaves a "
            f"low of ${p_low / 100:,.2f} on {p_day} "
            f"({'+' if p_low >= f.floor_cents else '-'}"
            f"${abs(p_low - f.floor_cents) / 100:,.2f} vs. the floor). Most that day: "
            f"${max(f.spendable_on(f.purchase.date), 0) / 100:,.2f}"
        )
    for line in f.not_counted:
        typer.echo(f"! {line}")


@app.command("holdings")
def holdings_cmd(
    account: int | None = typer.Option(None, help="Only this account id."),
) -> None:
    """Investment positions, gain, allocation and 12-month activity (what Claude sees)."""
    _ready_db()
    with make_session_factory(get_engine())() as session:
        pf = holdings_q.portfolio(session, now_local().date(), account)
    if not pf.accounts:
        with make_session_factory(get_engine())() as session:
            linked = session.scalar(
                select(func.count(Account.id))
                .join(Item, Item.id == Account.item_id)
                .where(Account.type.in_(("investment", "brokerage")), Item.status != "revoked")
            )
        if linked:
            typer.echo(
                f"{linked} investment account(s) linked, but Plaid hasn't sent any positions "
                "yet. Sync again in a few minutes (`sync --item ID`)."
            )
        else:
            typer.echo("No holdings yet. Link a brokerage with `link --investments`, then sync.")
        return

    def usd(cents: int | None) -> str:
        return "-" if cents is None else f"${cents / 100:,.2f}"

    for h in pf.accounts:
        typer.echo(
            f"{h.account} [id {h.account.id}]: {usd(h.value_cents)} in holdings on {h.date}, "
            f"balance {usd(h.balance_cents)}"
        )
    typer.echo("")
    for p in pf.positions:
        label = (p.ticker or p.name or "?")[:28]
        gain = "" if p.gain_cents is None else f"  gain {usd(p.gain_cents)}"
        basis = usd(None if p.is_cash else p.cost_basis_cents)
        typer.echo(
            f"{label:<28} {p.quantity:>14,.4f}  {usd(p.value_cents):>14}  basis {basis:>14}{gain}"
        )
    unknown = (
        f" ({usd(pf.basis_unknown_cents)} with no cost basis reported)"
        if pf.basis_unknown_cents
        else ""
    )
    typer.echo(
        f"\nTotal {usd(pf.value_cents)}; unrealized gain {usd(pf.gain_cents)} on "
        f"{usd(pf.cost_basis_cents)} cost basis{unknown}"
    )
    total = pf.value_cents or 1
    shares = ", ".join(f"{t} {100 * c / total:.1f}%" for t, c in pf.allocation.items())
    typer.echo(f"Allocation: {shares}")
    a = pf.activity
    typer.echo(
        f"Last 12 months: added {usd(a.money_added_cents)}, withdrawn "
        f"{usd(a.money_withdrawn_cents)}, dividends/interest {usd(a.dividends_interest_cents)}, "
        f"bought {usd(a.bought_cents)}, sold {usd(a.sold_cents)}, fees {usd(a.fees_cents)}"
    )


# --- first-run wizard (Phase 6a, chunk 47) -------------------------------------------


def _setup_ui() -> setup_wizard.Ui:
    def prompt(text: str, default: str, hide: bool) -> str:
        if hide:
            return str(typer.prompt(text, hide_input=True, default="", show_default=False))
        return str(typer.prompt(text, default=default, show_default=bool(default)))

    return setup_wizard.Ui(
        confirm=lambda text, default: typer.confirm(text, default=default),
        prompt=prompt,
        echo=typer.echo,
    )


def _setup_actions() -> setup_wizard.Actions:
    last_url: list[str] = []

    def fresh_settings() -> Settings:
        """Settings re-read from .env (the wizard may have just changed it)."""
        get_settings.cache_clear()
        settings = get_settings()
        if last_url and last_url[-1] != settings.database_url:
            get_engine.cache_clear()  # PLAID_ENV changed, so the database file did too
        last_url[:] = [settings.database_url]
        return settings

    def store_keys(env: PlaidEnv, client_id: str, secret: str) -> None:
        secrets.set_plaid_credentials(client_id, secret, env)
        _note_keys()

    def verify_keys(env: PlaidEnv) -> str | None:
        try:
            PlaidClient(env, secrets.get_plaid_credentials(env)).create_link_token(
                "credential-check"
            )
        except PlaidError as exc:
            return f"{exc.error_type}/{exc.error_code}"
        return None

    def counts() -> tuple[int, int]:
        url = get_settings().database_url
        parsed = make_url(url)
        if parsed.get_backend_name() == "sqlite" and not Path(parsed.database or "").is_file():
            return 0, 0
        if not is_at_head(url):
            return 0, 0
        with make_session_factory(get_engine())() as session:
            return setup_q.bank_counts(session)

    def do_link() -> None:
        # Declined or refused: the wizard re-checks what's linked either way.
        with contextlib.suppress(typer.Exit):
            link(port=LINK_PORT, open_browser=True, container=False, investments=False)

    def do_sync() -> bool:
        try:
            sync_cmd(item=None, balances=True)
        except typer.Exit:
            return False
        return True

    def build_web(pnpm: list[str]) -> bool:
        for step in (["install", "--frozen-lockfile"], ["build"]):
            if subprocess.run([*pnpm, *step], cwd=REPO_ROOT / "web", check=False).returncode:  # noqa: S603
                return False
        return True

    domain = f"gui/{os.getuid()}"
    return setup_wizard.Actions(
        settings=fresh_settings,
        store_label=secrets.store_label,
        has_keys=secrets.has_plaid_credentials,
        store_keys=store_keys,
        verify_keys=verify_keys,
        ready_db=_ready_db,
        counts=counts,
        link=do_link,
        first_sync=do_sync,
        build_web=build_web,
        job_loaded=lambda s: _launchctl("print", f"{domain}/{launchd.LABELS[s]}").returncode == 0,
        install_job=lambda s: _install_one(s, domain),
        tailnet_name=setup_wizard.tailnet_name,
    )


@app.command("setup")
def setup(
    check: bool = typer.Option(False, "--check", help="Only report where setup stands."),
) -> None:
    """First-run wizard: keys, database, dashboard, first bank, jobs. Safe to re-run."""
    if Path.cwd().resolve() != REPO_ROOT and not in_container():
        typer.echo(f"Run this from the repo folder: cd {REPO_ROOT}", err=True)
        raise typer.Exit(code=2)
    host = setup_wizard.Host(
        system=platform.system(),
        in_container=in_container(),
        python=(sys.version_info.major, sys.version_info.minor),
        repo=REPO_ROOT,
        home=Path.home(),
    )
    wizard = setup_wizard.Wizard(_setup_ui(), host, _setup_actions(), check=check)
    results = wizard.run()
    if any(r.status == "failed" for r in results):
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
