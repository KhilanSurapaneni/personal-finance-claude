"""Entry point.

    uv run python -m mcp_server --stdio               # Claude Desktop / Claude Code
    uv run python -m mcp_server --http --port 8765    # phone, via Cloudflare Tunnel

stdio: stdout carries the protocol, so logging goes to stderr.
HTTP: listens on 127.0.0.1 only; every request must carry a valid Cloudflare
Access sign-in (see ``mcp_server.auth``). It refuses to start without the
Access settings, and never offers developer tools.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

from common.config import Settings, get_settings, in_container, now_local
from common.redact import install_redaction
from db.migrate import check_views, is_at_head
from db.session import (
    get_engine,
    make_audit_engine,
    make_profile_engine,
    make_session_factory,
)
from mcp_server.audit import AuditSink
from mcp_server.auth import AccessConfig, AccessVerifier
from mcp_server.server import build_server
from mcp_server.tools._common import ToolEnv

HTTP_BIND = "127.0.0.1"  # never 0.0.0.0: Cloudflare Tunnel is the only way in


def main(argv: list[str] | None = None) -> int:
    """Parse arguments, check the database, and serve."""
    parser = argparse.ArgumentParser(prog="mcp_server", description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--stdio", action="store_true", help="serve over stdio")
    group.add_argument("--http", action="store_true", help="Streamable HTTP at /mcp")
    parser.add_argument("--port", type=int, default=8765, help="HTTP port (127.0.0.1 only)")
    args = parser.parse_args(argv)

    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    install_redaction()
    settings = get_settings()
    if args.http:
        missing = settings.http_settings_missing()
        if missing:
            parser.error(f"--http needs these settings in .env: {', '.join(missing)}")
        if settings.dev_sql_tool:
            parser.error("DEV_SQL_TOOL is for stdio only; unset it to serve --http")
    url = make_url(settings.database_url)
    if url.get_backend_name() == "sqlite" and not Path(url.database or "").is_file():
        parser.error(f"no database at {url.database}; run `uv run python -m sync.cli db upgrade`")
    if not is_at_head(settings.database_url) or not check_views(settings.database_url):
        parser.error(
            "database schema or views are out of date; run `uv run python -m sync.cli db upgrade`"
        )
    env = ToolEnv(
        session_factory=make_session_factory(get_engine(read_only=True)),
        now=lambda: now_local(settings),
        categories=settings.enable_categories,
        audit=AuditSink(make_session_factory(make_audit_engine(settings.database_url))),
        profile_writer=make_session_factory(make_profile_engine(settings.database_url)),
        plaid_env=settings.plaid_env.value,
        in_container=in_container(),
    )
    server = build_server(env)
    if args.http:
        serve_http(server, settings, args.port)
    else:
        server.run("stdio")
    return 0


def serve_http(server: Any, settings: Settings, port: int) -> None:
    """Serve ``/mcp`` on 127.0.0.1 behind the Access guard."""
    import uvicorn

    from mcp_server.http_app import build_http_app

    verifier = AccessVerifier(
        AccessConfig(
            issuer=settings.access_issuer,
            audience=settings.cf_access_aud.strip(),
            allowed_emails=settings.allowed_emails,
        )
    )
    app = build_http_app(
        server,
        verifier,
        public_host=settings.mcp_public_host.strip(),
        rate_per_min=settings.mcp_rate_limit_per_min,
    )
    uvicorn.run(
        app,
        host=HTTP_BIND,
        port=port,
        proxy_headers=False,
        server_header=False,
        date_header=False,
        log_level="info",
    )


if __name__ == "__main__":
    sys.exit(main())
