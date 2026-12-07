"""Entry point: ``uv run python -m api [--port 8766]``.

Serves the dashboard on 127.0.0.1 only. ``tailscale serve`` publishes it to
the owner's tailnet (CLAUDE.md §13.2); it is never exposed publicly.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from fastapi import FastAPI
from sqlalchemy.engine import make_url

from api.app import create_app
from common.config import AppMode, Settings, get_settings, in_container, now_local
from common.redact import install_redaction
from db.backups import sqlite_file
from db.migrate import check_views, is_at_head
from db.session import get_engine, make_dashboard_engine, make_session_factory

BIND = "127.0.0.1"  # never 0.0.0.0: Tailscale serve is the only way in
DEFAULT_PORT = 8766
WEB_DIR = Path(__file__).resolve().parents[1] / "web" / "build"


def database_problem(settings: Settings) -> str | None:
    """Why the database can't be served yet, or None."""
    url = make_url(settings.database_url)
    if url.get_backend_name() == "sqlite" and not Path(url.database or "").is_file():
        return f"no database at {url.database}; run `uv run python -m sync.cli db upgrade`"
    if not is_at_head(settings.database_url) or not check_views(settings.database_url):
        return "database schema or views are out of date; run `sync.cli db upgrade`"
    return None


def build_app(settings: Settings, web_dir: Path | None = WEB_DIR) -> FastAPI:
    """The dashboard app: reads on the read-only engine, actions on the narrow writer."""
    return create_app(
        make_session_factory(get_engine(read_only=True)),
        lambda: now_local(settings),
        hosts=settings.dashboard_host_set,
        web_dir=web_dir,
        demo=settings.app_mode is AppMode.DEMO,
        db_file=sqlite_file(settings.database_url),
        writer=make_session_factory(make_dashboard_engine(settings.database_url)),
        plaid_env=settings.plaid_env.value,
        in_container=in_container(),
    )


def main(argv: list[str] | None = None) -> int:
    """Check the database and serve the dashboard on 127.0.0.1."""
    parser = argparse.ArgumentParser(prog="api", description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="port (127.0.0.1 only)")
    args = parser.parse_args(argv)

    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    install_redaction()
    settings = get_settings()
    problem = database_problem(settings)
    if problem:
        parser.error(problem)

    import uvicorn

    uvicorn.run(
        build_app(settings),
        host=BIND,
        port=args.port,
        proxy_headers=False,
        server_header=False,
        date_header=False,
        log_level="info",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
