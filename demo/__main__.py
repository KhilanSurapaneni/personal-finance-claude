"""Run the demo: ``uv run python -m demo``.

Builds ``demo.db`` in the repo root from invented data (rebuilt on every run,
so it always ends today and any approvals from last time are reset), prints a
Claude Desktop config for the demo's MCP server, and serves the dashboard on
http://127.0.0.1:8767 with a DEMO badge. It runs with ``APP_MODE=demo``, so the
settings guard refuses any database but ``demo.db`` and any Plaid environment
but Sandbox; ``finance.db`` is never opened. No bank account, Plaid keys or
Cloudflare/Tailscale setup needed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
DEMO_DB = REPO / "demo.db"
WEB = REPO / "web"
PORT = 8767  # the real dashboard uses 8766; both can run at once
BIND = "127.0.0.1"
PNPM_VERSION = "10.34.9"  # web/package.json packageManager


def demo_env(db: Path | None = None) -> dict[str, str]:
    """The settings every demo process runs with (they beat anything in .env)."""
    db = db or DEMO_DB
    return {"APP_MODE": "demo", "PLAID_ENV": "sandbox", "DATABASE_URL": f"sqlite:///{db}"}


def claude_desktop_config(db: Path | None = None) -> dict[str, Any]:
    """A ``claude_desktop_config.json`` entry that runs the MCP server on the demo data."""
    uv = shutil.which("uv") or "uv"
    return {
        "mcpServers": {
            "finance-demo": {
                "command": uv,
                "args": ["--directory", str(REPO), "run", "python", "-m", "mcp_server", "--stdio"],
                "env": demo_env(db),
            }
        }
    }


def _pnpm() -> list[str] | None:
    if shutil.which("pnpm"):
        return ["pnpm"]
    if shutil.which("npx"):
        return ["npx", "-y", f"pnpm@{PNPM_VERSION}"]
    return None


def ensure_web(build: bool) -> Path | None:
    """The built dashboard (``web/build``), building it first if needed and possible."""
    from api.__main__ import WEB_DIR
    from api.app import SPA_PAGES

    if any((WEB_DIR / page).is_file() for page in SPA_PAGES):
        return WEB_DIR
    pnpm = _pnpm()
    if not build or pnpm is None:
        print(
            "The dashboard isn't built yet and Node.js isn't available to build it.\n"
            "Install Node.js 24+, then run `pnpm install && pnpm build` in web/ "
            "(or rerun this). Serving the JSON API only.",
            file=sys.stderr,
        )
        return None
    print("Building the dashboard (first run only)...", file=sys.stderr)
    for step in (["install", "--frozen-lockfile"], ["build"]):
        subprocess.run([*pnpm, *step], cwd=WEB, check=True)  # noqa: S603 (fixed args)
    return WEB_DIR


def main(argv: list[str] | None = None) -> int:
    """Build demo.db, print the Claude Desktop config, serve the dashboard."""
    parser = argparse.ArgumentParser(prog="demo", description=__doc__)
    parser.add_argument("--port", type=int, default=PORT, help="dashboard port (127.0.0.1 only)")
    parser.add_argument("--no-serve", action="store_true", help="build demo.db and stop")
    parser.add_argument("--no-web-build", action="store_true", help="don't build web/ if missing")
    parser.add_argument("--date", type=dt.date.fromisoformat, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    os.environ.update(demo_env())  # before any settings are read
    from common.config import get_settings, now_local
    from demo.seed import DemoError, build_demo_db

    get_settings.cache_clear()
    settings = get_settings()  # the APP_MODE=demo guard runs here
    today = args.date or now_local(settings).date()
    try:
        build_demo_db(DEMO_DB, today, settings.zone, replace=True)
    except DemoError as exc:
        parser.error(str(exc))
    print(f"Built {DEMO_DB.name}: 24 months of invented data ending {today.isoformat()}.")
    print(
        "\nTo ask Claude about it, add this to Claude Desktop's claude_desktop_config.json\n"
        "(Settings → Developer → Edit Config), then restart Claude Desktop:\n"
    )
    print(json.dumps(claude_desktop_config(), indent=2))
    if args.no_serve:
        return 0

    web_dir = ensure_web(build=not args.no_web_build)
    import uvicorn

    from api.__main__ import build_app

    print(f"\nDashboard: http://{BIND}:{args.port}  (Ctrl-C to stop)\n")
    uvicorn.run(
        build_app(settings, web_dir=web_dir),
        host=BIND,
        port=args.port,
        proxy_headers=False,
        server_header=False,
        date_header=False,
        log_level="warning",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
