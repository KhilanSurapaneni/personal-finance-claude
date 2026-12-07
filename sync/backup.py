"""Nightly local backups of the SQLite database (CLAUDE.md Phase 5, chunk 29).

Plaid only serves about two years of history, so these copies become the
long-term record. Each night the ``sync`` daemon (and ``sync.cli backup``):

1. copies the database with SQLite's backup API, inside one read transaction
   on the source, so the copy is a consistent snapshot even while Claude or
   the dashboard write the audit log (WAL mode);
2. switches the copy to a standalone single file (journal mode DELETE),
   ``chmod 600``, and moves it into place atomically;
3. checks that it restores: ``PRAGMA integrity_check`` is ``ok`` and every
   table has the same row count as the source had at the moment of the copy;
4. prunes old copies: the 30 newest days, plus the newest copy of each of the
   12 most recent months. Copies made before ``reset-data`` are never pruned.

Offsite, encrypted copies are Phase 6b.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from db.backups import BackupFile, backup_dir, list_nightly, nightly_name

KEEP_DAILY = 30
KEEP_MONTHLY = 12


class BackupError(RuntimeError):
    """The backup couldn't be made or didn't pass its restore check."""


@dataclass
class BackupReport:
    """What one backup run did."""

    path: Path
    tables: int
    rows: int
    pruned: list[Path] = field(default_factory=list)


def _tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    ).fetchall()
    return [str(r[0]) for r in rows]


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        t: int(conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0])  # noqa: S608 (names from sqlite_master)
        for t in _tables(conn)
    }


def copy_database(db_file: Path, dest: Path) -> dict[str, int]:
    """Consistent single-file copy of ``db_file`` at ``dest`` (mode 600).

    Returns the source's row count per table, read in the same transaction as
    the copy, so the caller can check the copy against it.
    """
    if not db_file.is_file():
        raise BackupError(f"no database at {db_file}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.unlink(missing_ok=True)
    src = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, isolation_level=None)
    try:
        src.execute("BEGIN")  # one read snapshot for the counts and the copy
        counts = _counts(src)
        out = sqlite3.connect(tmp)
        try:
            src.backup(out)
            # The copy inherits WAL mode, which can't be opened read-only without
            # its side files; make it a standalone single-file database.
            out.execute("PRAGMA journal_mode=DELETE")
        finally:
            out.close()
        src.execute("COMMIT")
    finally:
        src.close()
    tmp.chmod(0o600)
    tmp.replace(dest)
    return counts


def check_restore(copy: Path, expected: dict[str, int]) -> list[str]:
    """Problems found when opening ``copy`` as a restore would; empty if it's good."""
    conn = sqlite3.connect(f"file:{copy}?mode=ro&immutable=1", uri=True)
    try:
        problems: list[str] = []
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            problems.append(f"integrity check: {result}")
        got = _counts(conn)
    finally:
        conn.close()
    for table, n in expected.items():
        if table not in got:
            problems.append(f"table {table} is missing")
        elif got[table] != n:
            problems.append(f"table {table} has {got[table]} rows, expected {n}")
    return problems


def to_keep(backups: list[BackupFile]) -> set[Path]:
    """The 30 newest days plus the newest copy of each of the 12 newest months."""
    newest_first = sorted(backups, key=lambda b: b.day, reverse=True)
    keep = {b.path for b in newest_first[:KEEP_DAILY]}
    months: dict[tuple[int, int], BackupFile] = {}
    for b in newest_first:
        months.setdefault((b.day.year, b.day.month), b)  # first seen = newest in month
    for b in list(months.values())[:KEEP_MONTHLY]:
        keep.add(b.path)
    return keep


def prune(db_file: Path) -> list[Path]:
    """Delete nightly backups outside the retention policy; return what was deleted."""
    backups = list_nightly(db_file)
    keep = to_keep(backups)
    removed = []
    for b in backups:
        if b.path not in keep:
            b.path.unlink(missing_ok=True)
            removed.append(b.path)
    return removed


def run_backup(db_file: Path, today: dt.date) -> BackupReport:
    """Make today's backup, check it restores, prune old ones.

    A copy that fails its check is deleted (it is never left looking like a
    good backup) and ``BackupError`` is raised.
    """
    dest = backup_dir(db_file) / nightly_name(db_file, today)
    try:
        counts = copy_database(db_file, dest)
    except sqlite3.Error as exc:
        raise BackupError(f"copy failed: {exc}") from exc
    problems = check_restore(dest, counts)
    if problems:
        dest.unlink(missing_ok=True)
        raise BackupError("restore check failed: " + "; ".join(problems))
    pruned = prune(db_file)
    return BackupReport(path=dest, tables=len(counts), rows=sum(counts.values()), pruned=pruned)


def is_due(db_file: Path, now: dt.datetime, *, max_age: dt.timedelta) -> bool:
    """True when there's no nightly backup newer than ``max_age``."""
    backups = list_nightly(db_file)
    if not backups:
        return True
    written = dt.datetime.fromtimestamp(backups[0].path.stat().st_mtime, tz=dt.UTC)
    return now - written > max_age
