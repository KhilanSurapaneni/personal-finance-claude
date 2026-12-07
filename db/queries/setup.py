"""Setup progress for a fresh install (Phase 6a, chunk 46).

Shared by the dashboard (``/api/status`` and the first-run screens) and Claude's
tools, so both explain the next setup step instead of showing zeros. Plain
reads only: whether Plaid keys are stored comes from ``setup_state``, which
``sync`` fills in (only ``sync`` may open the secret store).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

HOST_CLI = "uv run python -m sync.cli"
DOCKER_CLI = "docker compose --env-file .env -f deploy/docker-compose.yml run --rm"
# The Link page needs its port published to the host's 127.0.0.1 (docs/docker.md).
DOCKER_LINK = (
    f"{DOCKER_CLI} -p 127.0.0.1:8611:8611 sync python -m sync.cli link --no-open --container"
)

# Stages, in order. "ready" means there is data to show (at least one account synced).
STAGES = ("keys", "link", "first_sync", "ready")


@dataclass(frozen=True)
class Step:
    """One setup step and how to do it."""

    key: str  # keys | database | link | first_sync
    title: str
    done: bool
    detail: str
    command: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "title": self.title,
            "done": self.done,
            "detail": self.detail,
            "command": None if self.done else self.command,
        }


@dataclass(frozen=True)
class Setup:
    """Where a fresh install is, and what to do next."""

    stage: str
    steps: tuple[Step, ...]
    wizard: str = f"{HOST_CLI} setup"  # walks through every step (sync.cli setup)

    @property
    def ready(self) -> bool:
        return self.stage == "ready"

    @property
    def next_step(self) -> Step | None:
        return next((s for s in self.steps if not s.done), None) if not self.ready else None

    def as_dict(self) -> dict[str, Any]:
        nxt = self.next_step
        return {
            "stage": self.stage,
            "ready": self.ready,
            "next_step": nxt.as_dict() if nxt else None,
            "steps": [s.as_dict() for s in self.steps],
            "wizard": self.wizard,
        }


def keys_key(plaid_env: str) -> str:
    """The ``setup_state`` key for "Plaid keys are stored for this environment"."""
    return f"plaid_keys:{plaid_env}"


def _count(session: Session, sql: str, **params: Any) -> int:
    return int(session.execute(text(sql), params).scalar_one())


def bank_counts(session: Session) -> tuple[int, int]:
    """(institutions linked, institutions with synced or imported data); revoked ones excluded."""
    linked = _count(session, "SELECT COUNT(*) FROM items WHERE status <> 'revoked'")
    synced = _count(
        session,
        """
        SELECT COUNT(*) FROM items i
        WHERE i.status <> 'revoked'
          AND (i.last_synced_at IS NOT NULL
               OR EXISTS (SELECT 1 FROM accounts a JOIN balance_snapshots b ON b.account_id = a.id
                          WHERE a.item_id = i.id)
               OR EXISTS (SELECT 1 FROM accounts a JOIN transactions t ON t.account_id = a.id
                          WHERE a.item_id = i.id))
        """,
    )
    return linked, synced


def setup_progress(session: Session, plaid_env: str, *, in_container: bool = False) -> Setup:
    """The install's setup steps; ``plaid_env`` is the environment the install uses."""
    cli = f"{DOCKER_CLI} sync python -m sync.cli" if in_container else HOST_CLI
    link = DOCKER_LINK if in_container else f"{cli} link"
    plaid_items = _count(
        session, "SELECT COUNT(*) FROM items WHERE status <> 'revoked' AND source = 'plaid'"
    )
    linked, synced = bank_counts(session)
    marked = _count(
        session,
        "SELECT COUNT(*) FROM setup_state WHERE key = :key AND done = TRUE",
        key=keys_key(plaid_env),
    )
    keys = bool(marked or plaid_items)  # a linked bank means keys were stored
    if synced:
        stage = "ready"
    elif linked:
        stage = "first_sync"
    elif keys:
        stage = "link"
    else:
        stage = "keys"
    steps = (
        Step(
            "keys",
            f"Store your Plaid keys ({plaid_env})",
            keys,
            "Copy the client ID and secret from the Plaid dashboard (dashboard.plaid.com → "
            "Developers → Keys). Only the sync service can read them; the dashboard and "
            "Claude never see them.",
            f"{cli} secrets set-plaid --env {plaid_env}",
        ),
        Step("database", "Create the database", True, "Created and up to date."),
        Step(
            "link",
            "Link your first bank",
            bool(linked),
            "Opens Plaid Link in your browser to connect a bank, card or brokerage account.",
            link,
        ),
        Step(
            "first_sync",
            "Run the first sync",
            bool(synced),
            "Pulls transactions and balances. The sync service does this every 30 minutes; "
            "run it now to skip the wait.",
            f"{cli} sync",
        ),
    )
    wizard = f"{DOCKER_CLI} -p 127.0.0.1:8611:8611 sync python -m sync.cli setup"
    return Setup(stage, steps, wizard if in_container else f"{HOST_CLI} setup")
