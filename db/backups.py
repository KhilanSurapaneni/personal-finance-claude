"""Where the nightly backups live and what's there (read only).

``sync.backup`` makes the copies; this module only lists them, so the
dashboard ``api`` can show the last backup without importing ``sync``.
Backups sit next to the database in ``backups/`` (git-ignored), one file per
day: ``<db stem>-YYYY-MM-DD.db``. Copies made before ``reset-data``
(``…-before-reset-…``) live there too but aren't nightly backups.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.engine import make_url

BACKUP_DIR_NAME = "backups"
STALE_AFTER = dt.timedelta(hours=36)  # one missed night is fine; two isn't


@dataclass(frozen=True)
class BackupFile:
    """One nightly backup."""

    day: dt.date
    path: Path
    size_bytes: int


def sqlite_file(database_url: str) -> Path | None:
    """The SQLite database file for ``database_url``, or None for other databases."""
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        return None
    return Path(url.database).resolve()


def backup_dir(db_file: Path) -> Path:
    """The folder that holds ``db_file``'s backups."""
    return db_file.parent / BACKUP_DIR_NAME


def nightly_name(db_file: Path, day: dt.date) -> str:
    """File name of ``db_file``'s nightly backup for ``day``."""
    return f"{db_file.stem}-{day.isoformat()}.db"


def list_nightly(db_file: Path) -> list[BackupFile]:
    """``db_file``'s nightly backups, newest first."""
    folder = backup_dir(db_file)
    if not folder.is_dir():
        return []
    pattern = re.compile(rf"^{re.escape(db_file.stem)}-(\d{{4}}-\d{{2}}-\d{{2}})\.db$")
    found: list[BackupFile] = []
    for path in folder.iterdir():
        match = pattern.match(path.name)
        if not match or not path.is_file():
            continue
        try:
            day = dt.date.fromisoformat(match.group(1))
        except ValueError:
            continue
        found.append(BackupFile(day=day, path=path, size_bytes=path.stat().st_size))
    return sorted(found, key=lambda b: b.day, reverse=True)


def last_backup_at(db_file: Path) -> dt.datetime | None:
    """When the newest nightly backup was written (UTC), or None."""
    backups = list_nightly(db_file)
    if not backups:
        return None
    return dt.datetime.fromtimestamp(backups[0].path.stat().st_mtime, tz=dt.UTC)


def summary(db_file: Path | None, now: dt.datetime) -> dict[str, object]:
    """Last backup and whether it's overdue, for the CLI and the dashboard."""
    if db_file is None:
        return {"last_at": None, "count": 0, "stale": False, "supported": False}
    backups = list_nightly(db_file)
    last = last_backup_at(db_file)
    return {
        "last_at": None if last is None else last.astimezone(now.tzinfo),
        "count": len(backups),
        "stale": last is None or now - last > STALE_AFTER,
        "supported": True,
    }
