"""macOS LaunchAgents for the laptop phase (CLAUDE.md §12).

Four background jobs, each started at login and restarted if it exits:

- ``sync``   — ``sync.cli daemon``: syncs every 30 minutes, catches up after sleep.
- ``mcp``    — ``mcp_server --http --port 8765`` on 127.0.0.1 (phone access).
- ``tunnel`` — ``cloudflared tunnel run``: the only way in from outside.
- ``web``    — ``api --port 8766`` on 127.0.0.1: the read-only dashboard, which
  ``tailscale serve`` publishes to the owner's tailnet only (CLAUDE.md §13.2).

Plists hold only non-secret settings (environment, database path). Plaid
credentials and access tokens stay in the Keychain; the MCP server's Cloudflare
Access settings are read from the repo's ``.env`` (``uv --directory`` runs in the
repo). The tunnel's credentials stay in ``~/.cloudflared``.
"""

from __future__ import annotations

import plistlib
import shutil
from pathlib import Path
from typing import Any

from common.config import PlaidEnv, Settings

SERVICES = ("sync", "mcp", "tunnel", "web")
LABELS = {s: f"com.finance.{s}" for s in SERVICES}
LABEL = LABELS["sync"]
MCP_PORT = 8765
WEB_PORT = 8766
PORTS = {"mcp": MCP_PORT, "web": WEB_PORT}
# If a job exits, wait this long before launchd restarts it.
THROTTLE = {"sync": 300, "mcp": 30, "tunnel": 30, "web": 30}
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def agent_path(home: Path | None = None, service: str = "sync") -> Path:
    return (home or Path.home()) / "Library" / "LaunchAgents" / f"{LABELS[service]}.plist"


def log_path(home: Path | None = None, service: str = "sync") -> Path:
    return (home or Path.home()) / "Library" / "Logs" / "personal-finance" / f"{service}.log"


def tunnel_config(home: Path | None = None) -> Path:
    return (home or Path.home()) / ".cloudflared" / "config.yml"


def _absolute_sqlite_url(url: str, repo: Path) -> str:
    """launchd has no working directory we control: make relative SQLite paths absolute."""
    prefix = "sqlite:///"
    if url.startswith(prefix) and not url.startswith(prefix + "/"):
        return prefix + str((repo / url[len(prefix) :]).resolve())
    return url


def _which(name: str) -> str:
    path = shutil.which(name) or shutil.which(name, path="/opt/homebrew/bin:/usr/local/bin")
    if path is None:
        raise ValueError(f"can't find `{name}` on PATH")
    return path


def _app_env(settings: Settings, repo: Path) -> dict[str, str]:
    return {
        "APP_MODE": settings.app_mode.value,
        "PLAID_ENV": settings.plaid_env.value,
        "DATABASE_URL": _absolute_sqlite_url(settings.database_url, repo),
        "TZ": settings.tz,
        "PLAID_ITEM_CAP": str(settings.plaid_item_cap),
        "PATH": SYSTEM_PATH,
        "PYTHONUNBUFFERED": "1",  # log lines reach the file immediately
    }


def _program(settings: Settings, repo: Path, home: Path | None, service: str) -> list[str]:
    if service == "tunnel":
        config = tunnel_config(home)
        if not config.is_file():
            raise ValueError(f"no tunnel config at {config} (see docs/cloudflare.md)")
        return [_which("cloudflared"), "tunnel", "--no-autoupdate", "--config", str(config), "run"]
    uv = [_which("uv"), "--directory", str(repo), "run", "python", "-m"]
    if service == "mcp":
        missing = settings.http_settings_missing()
        if missing:
            raise ValueError(f".env is missing {', '.join(missing)} (see docs/cloudflare.md)")
        return [*uv, "mcp_server", "--http", "--port", str(MCP_PORT)]
    if service == "web":
        if not (repo / "web" / "build" / "200.html").is_file():
            raise ValueError("the dashboard isn't built yet: cd web && pnpm install && pnpm build")
        return [*uv, "api", "--port", str(WEB_PORT)]
    return [*uv, "sync.cli", "daemon"]


def build_plist(
    settings: Settings, repo: Path, home: Path | None = None, service: str = "sync"
) -> dict[str, Any]:
    """The LaunchAgent definition for one service. Production (real data) only."""
    if service not in SERVICES:
        raise ValueError(f"unknown service {service!r}; choose from {', '.join(SERVICES)}")
    if settings.plaid_env is not PlaidEnv.PRODUCTION:
        raise ValueError("background jobs are for PLAID_ENV=production only")
    log = str(log_path(home, service))
    env = {"PATH": SYSTEM_PATH} if service == "tunnel" else _app_env(settings, repo)
    return {
        "Label": LABELS[service],
        "ProgramArguments": _program(settings, repo, home, service),
        "EnvironmentVariables": env,
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": THROTTLE[service],
        "ProcessType": "Background",
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def write_agent(plist: dict[str, Any], home: Path | None = None) -> Path:
    """Write the plist (mode 600) and create the log directory. Returns the plist path."""
    service = next(s for s, label in LABELS.items() if label == plist["Label"])
    path = agent_path(home, service)
    path.parent.mkdir(parents=True, exist_ok=True)
    log_path(home, service).parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(plist))
    path.chmod(0o600)
    return path
