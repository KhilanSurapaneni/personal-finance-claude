"""``sync.cli setup``: a first-run wizard that is safe to re-run (Phase 6a, chunk 47).

Each step looks at what is already in place first, says what it found or did,
and asks before changing anything. Nothing here talks to Plaid or launchd
directly: ``sync.cli`` passes the real actions in (``Actions``), so every step
can be tested with fakes.

Steps: prerequisites → settings (.env) → Plaid keys → database → dashboard
build → first bank → first sync → phone-access settings → background jobs →
the Cloudflare and Tailscale steps, printed with this install's values.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from common.config import PlaidEnv, Settings
from db.queries.setup import DOCKER_CLI, DOCKER_LINK, HOST_CLI

Status = Literal["done", "did", "todo", "skipped", "failed"]
MARKS: dict[Status, str] = {"done": "✓", "did": "✓", "todo": "→", "skipped": "-", "failed": "✗"}
MIN_PYTHON = (3, 12)
COMPOSE = "docker compose --env-file .env -f deploy/docker-compose.yml"
MCP_PORT = 8765
WEB_PORT = 8766
# Settings the wizard may write to .env. Never secrets: those go to the secret store.
ENV_KEYS = frozenset(
    {
        "PLAID_ENV",
        "TZ",
        "MCP_PUBLIC_HOST",
        "CF_ACCESS_TEAM_DOMAIN",
        "CF_ACCESS_AUD",
        "MCP_ALLOWED_EMAILS",
        "DASHBOARD_HOSTS",
    }
)
TAILSCALE_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


@dataclass(frozen=True)
class StepResult:
    """What one step found or did."""

    step: str
    status: Status
    message: str
    command: str | None = None

    def line(self) -> str:
        text = f"{MARKS[self.status]} {self.step}: {self.message}"
        return f"{text}\n    {self.command}" if self.command else text


@dataclass
class Ui:
    """How the wizard talks to the owner (typer in the CLI, scripted in tests)."""

    confirm: Callable[[str, bool], bool]
    prompt: Callable[[str, str, bool], str]  # (text, default, hide_input) -> answer
    echo: Callable[[str], None]


@dataclass(frozen=True)
class Host:
    """Facts about the machine the wizard runs on."""

    system: str  # platform.system(): Darwin, Linux, ...
    in_container: bool
    python: tuple[int, int]
    repo: Path
    home: Path
    which: Callable[[str], str | None] = shutil.which

    @property
    def platform(self) -> Literal["macos", "docker", "other"]:
        if self.in_container:
            return "docker"
        return "macos" if self.system == "Darwin" else "other"

    @property
    def cli(self) -> str:
        return f"{DOCKER_CLI} sync python -m sync.cli" if self.in_container else HOST_CLI

    def pnpm(self) -> list[str] | None:
        if self.which("pnpm"):
            return ["pnpm"]
        if self.which("npx"):
            return ["npx", "-y", "pnpm@10.34.9"]
        return None


@dataclass
class Actions:
    """The real work, supplied by ``sync.cli`` (fakes in tests)."""

    settings: Callable[[], Settings]  # fresh settings (re-read after .env changes)
    store_label: Callable[[], str]
    has_keys: Callable[[PlaidEnv], bool]
    store_keys: Callable[[PlaidEnv, str, str], None]
    verify_keys: Callable[[PlaidEnv], str | None]  # None if Plaid accepts them, else why not
    ready_db: Callable[[], None]
    counts: Callable[[], tuple[int, int]]  # (banks linked, banks synced)
    link: Callable[[], None]
    first_sync: Callable[[], bool]
    build_web: Callable[[list[str]], bool]
    job_loaded: Callable[[str], bool]
    install_job: Callable[[str], bool]
    tailnet_name: Callable[[], str | None] = lambda: None


@dataclass
class Wizard:
    """One run of the wizard. ``check`` reports only and changes nothing."""

    ui: Ui
    host: Host
    act: Actions
    check: bool = False
    results: list[StepResult] = field(default_factory=list)

    def _ask(self, text: str, default: bool) -> bool:
        return not self.check and self.ui.confirm(text, default)

    def _record(self, result: StepResult) -> StepResult:
        self.results.append(result)
        self.ui.echo(result.line())
        return result

    # --- steps --------------------------------------------------------------------

    def prerequisites(self) -> StepResult:
        h = self.host
        found: list[str] = []
        missing: list[str] = []
        if h.python < MIN_PYTHON:
            return self._record(
                StepResult(
                    "Prerequisites",
                    "failed",
                    f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ is needed "
                    f"(this is {h.python[0]}.{h.python[1]}). Install uv, which brings its own.",
                )
            )
        found.append(f"Python {h.python[0]}.{h.python[1]}")
        if h.platform == "docker":
            return self._record(
                StepResult("Prerequisites", "done", "running inside the Docker image")
            )
        for tool, why in (("uv", "runs the app"), ("launchctl", "background jobs")):
            if tool == "launchctl" and h.platform != "macos":
                continue
            (found if h.which(tool) else missing).append(
                tool if h.which(tool) else f"{tool} ({why})"
            )
        (found if h.pnpm() else missing).append(
            "Node.js/pnpm" if h.pnpm() else "Node.js 24+ (builds the dashboard)"
        )
        optional = [t for t in ("cloudflared", "tailscale") if not self._has_tool(t)]
        message = f"found {', '.join(found)}"
        if missing:
            message += f"; missing {', '.join(missing)}"
        if optional:
            message += f"; for phone access later: {', '.join(optional)}"
        if h.platform == "other":
            message += ". Background jobs need macOS (launchd) or Docker: see docs/docker.md"
        return self._record(StepResult("Prerequisites", "todo" if missing else "done", message))

    def _has_tool(self, name: str) -> bool:
        if self.host.which(name):
            return True
        return name == "tailscale" and Path(TAILSCALE_APP).is_file()

    def settings(self) -> StepResult:
        env_file = self.host.repo / ".env"
        if self.host.platform == "docker":
            s = self.act.settings()
            return self._record(
                StepResult(
                    "Settings",
                    "done",
                    f"from the host's .env via Compose: PLAID_ENV={s.plaid_env.value}, TZ={s.tz}",
                )
            )
        created = False
        if not env_file.exists():
            example = self.host.repo / ".env.example"
            if not example.is_file() or not self._ask(
                "There's no .env yet. Create it from .env.example?", True
            ):
                return self._record(
                    StepResult(
                        "Settings", "todo", "no .env (defaults apply)", "cp .env.example .env"
                    )
                )
            shutil.copyfile(example, env_file)
            env_file.chmod(0o600)
            created = True
        s = self.act.settings()
        changes: dict[str, str] = {}
        # Ask only when .env is new or doesn't set these yet, so a re-run asks nothing.
        set_already = env_keys_set(env_file)
        if not self.check and (created or "PLAID_ENV" not in set_already):
            plaid_env = self._choose(
                "Plaid environment (sandbox = test banks, production = your real accounts)",
                s.plaid_env.value,
                lambda v: v in {e.value for e in PlaidEnv},
            )
            if plaid_env != s.plaid_env.value or "PLAID_ENV" not in set_already:
                changes["PLAID_ENV"] = plaid_env
        if not self.check and (created or "TZ" not in set_already):
            tz = self._choose(
                "Your time zone (IANA name, e.g. America/New_York)", s.tz, _valid_zone
            )
            if tz != s.tz or "TZ" not in set_already:
                changes["TZ"] = tz
        if changes:
            update_env_file(env_file, changes)
        s = self.act.settings()
        summary = f"PLAID_ENV={s.plaid_env.value}, TZ={s.tz}, database {s.database_url}"
        if created or changes:
            what = "created .env" if created else "updated .env"
            return self._record(StepResult("Settings", "did", f"{what}: {summary}"))
        return self._record(StepResult("Settings", "done", summary))

    def _choose(self, text: str, current: str, ok: Callable[[str], bool]) -> str:
        for _ in range(3):
            answer = self.ui.prompt(text, current, False).strip()
            if ok(answer):
                return answer
            self.ui.echo(f"  {answer!r} isn't valid.")
        return current

    def keys(self) -> StepResult:
        env = self.act.settings().plaid_env
        store = self.act.store_label()
        if self.act.has_keys(env):
            return self._record(
                StepResult("Plaid keys", "done", f"{env.value} keys are stored in {store}")
            )
        command = f"{self.host.cli} secrets set-plaid --env {env.value}"
        if not self._ask(f"Store your Plaid {env.value} keys in {store} now?", True):
            return self._record(StepResult("Plaid keys", "todo", "not stored yet", command))
        self.ui.echo(
            "  From dashboard.plaid.com → Developers → Keys. Typing is hidden; the keys go "
            "to the secret store only, never to .env, logs or the database."
        )
        client_id = self.ui.prompt("Plaid client_id", "", True).strip()
        secret = self.ui.prompt("Plaid secret", "", True).strip()
        if not client_id or not secret:
            return self._record(StepResult("Plaid keys", "todo", "nothing entered", command))
        self.act.store_keys(env, client_id, secret)
        message = f"stored {env.value} keys in {store}"
        if self._ask("Check them with Plaid now? (creates no Item, uses no plan slot)", True):
            problem = self.act.verify_keys(env)
            if problem:
                return self._record(
                    StepResult(
                        "Plaid keys",
                        "failed",
                        f"{message}, but Plaid refused them ({problem}); store them again",
                        command,
                    )
                )
            message += "; Plaid accepted them"
        return self._record(StepResult("Plaid keys", "did", message))

    def database(self) -> StepResult:
        if self.check:
            return self._record(StepResult("Database", "skipped", "not checked in --check mode"))
        self.act.ready_db()
        return self._record(
            StepResult("Database", "done", f"up to date at {self.act.settings().database_url}")
        )

    def dashboard(self) -> StepResult:
        if self.host.platform == "docker":
            return self._record(StepResult("Dashboard", "done", "built into the Docker image"))
        built = self.host.repo / "web" / "build" / "200.html"
        if built.is_file():
            return self._record(
                StepResult(
                    "Dashboard",
                    "done",
                    "already built (after pulling frontend changes: cd web && pnpm build)",
                )
            )
        pnpm = self.host.pnpm()
        command = "cd web && pnpm install --frozen-lockfile && pnpm build"
        if pnpm is None:
            return self._record(
                StepResult("Dashboard", "todo", "not built; install Node.js 24+ first", command)
            )
        if not self._ask("Build the dashboard now? (a minute or two)", True):
            return self._record(StepResult("Dashboard", "todo", "not built yet", command))
        if not self.act.build_web(pnpm):
            return self._record(StepResult("Dashboard", "failed", "the build failed", command))
        return self._record(StepResult("Dashboard", "did", "built web/build"))

    def bank(self) -> StepResult:
        linked, _ = self.act.counts()
        env = self.act.settings().plaid_env
        command = DOCKER_LINK if self.host.in_container else f"{self.host.cli} link"
        if linked:
            more = f"; add more with `{self.host.cli} link` (each uses a Plaid plan slot)"
            return self._record(StepResult("First bank", "done", f"{linked} linked{more}"))
        if not self.act.has_keys(env):
            return self._record(
                StepResult("First bank", "skipped", "store your Plaid keys first", command)
            )
        if self.host.in_container:
            # The Link page needs a port published to the host, which this run doesn't have.
            return self._record(
                StepResult(
                    "First bank",
                    "todo",
                    "run this from the host, then open http://127.0.0.1:8611/",
                    command,
                )
            )
        if not self._ask(
            "Open the Plaid Link page now to connect your first bank? (Ctrl+C there when done)",
            True,
        ):
            return self._record(StepResult("First bank", "todo", "none linked yet", command))
        self.act.link()
        linked, _ = self.act.counts()
        if linked:
            return self._record(StepResult("First bank", "did", f"{linked} linked"))
        return self._record(StepResult("First bank", "todo", "none linked yet", command))

    def first_sync(self) -> StepResult:
        linked, synced = self.act.counts()
        command = f"{self.host.cli} sync"
        if not linked:
            return self._record(StepResult("First sync", "skipped", "link a bank first"))
        if synced:
            return self._record(StepResult("First sync", "done", f"{synced} of {linked} synced"))
        if not self._ask("Run the first sync now?", True):
            return self._record(
                StepResult(
                    "First sync", "todo", "the sync job will do it within 30 minutes", command
                )
            )
        ok = self.act.first_sync()
        _, synced = self.act.counts()
        if ok and synced:
            return self._record(StepResult("First sync", "did", f"{synced} of {linked} synced"))
        return self._record(
            StepResult("First sync", "failed", "the sync reported an error", command)
        )

    def phone_settings(self) -> StepResult:
        s = self.act.settings()
        missing = s.http_settings_missing()
        tailnet = s.dashboard_hosts.strip()
        if not missing and tailnet:
            return self._record(
                StepResult(
                    "Phone settings",
                    "done",
                    f"Claude connector host {s.mcp_public_host}, dashboard host {tailnet}",
                )
            )
        if self.host.platform == "docker" or not self._ask(
            "Fill in the phone-access settings (Cloudflare and Tailscale) in .env now? "
            "You can do this later.",
            False,
        ):
            gaps = [*missing, *([] if tailnet else ["DASHBOARD_HOSTS"])]
            return self._record(
                StepResult("Phone settings", "todo", f".env still needs {', '.join(gaps)}")
            )
        values: dict[str, str] = {}
        if missing:
            self.ui.echo("  Cloudflare (docs/cloudflare.md): leave blank to skip one.")
            asks = (
                ("MCP_PUBLIC_HOST", "Public hostname for Claude (e.g. mcp.example.com)",
                 s.mcp_public_host),
                ("CF_ACCESS_TEAM_DOMAIN", "Access team domain (e.g. myteam.cloudflareaccess.com)",
                 s.cf_access_team_domain),
                ("CF_ACCESS_AUD", "Access application AUD tag", s.cf_access_aud),
                ("MCP_ALLOWED_EMAILS", "Your email (the only one allowed in)",
                 s.mcp_allowed_emails),
            )  # fmt: skip
            for key, text, current in asks:
                answer = self.ui.prompt(text, current or "", False).strip()
                if answer and answer != (current or ""):
                    values[key] = answer
        if not tailnet:
            detected = self.act.tailnet_name() or ""
            answer = self.ui.prompt(
                "This computer's tailnet name (e.g. my-mac.tail1234.ts.net)", detected, False
            ).strip()
            if answer:
                values["DASHBOARD_HOSTS"] = answer.rstrip(".")
        if values:
            update_env_file(self.host.repo / ".env", values)
        s = self.act.settings()
        gaps = [
            *s.http_settings_missing(),
            *([] if s.dashboard_hosts.strip() else ["DASHBOARD_HOSTS"]),
        ]
        status: Status = "did" if values else "todo"
        message = f"saved {', '.join(sorted(values))} to .env" if values else "nothing saved"
        if gaps:
            message += f"; still needs {', '.join(gaps)}"
        return self._record(StepResult("Phone settings", status, message))

    def jobs(self) -> StepResult:
        s = self.act.settings()
        h = self.host
        if h.platform == "docker":
            return self._record(
                StepResult(
                    "Background jobs",
                    "todo",
                    "start them from the host (add --profile dashboard for the phone dashboard)",
                    f"{COMPOSE} up -d",
                )
            )
        if h.platform != "macos":
            return self._record(
                StepResult(
                    "Background jobs", "todo", "on Linux, run the app with Docker (docs/docker.md)"
                )
            )
        if s.plaid_env is not PlaidEnv.PRODUCTION:
            return self._record(
                StepResult(
                    "Background jobs",
                    "skipped",
                    "they run only with PLAID_ENV=production; with Sandbox, sync by hand",
                    f"{h.cli} sync",
                )
            )
        ready, waiting = self._job_readiness(s)
        loaded = [j for j in ready if self.act.job_loaded(j)]
        to_install = [j for j in ready if j not in loaded]
        notes = [f"{j}: {why}" for j, why in waiting.items()]
        if not to_install:
            message = f"running: {', '.join(loaded) or 'none'}"
            status: Status = "done" if not waiting else "todo"
            return self._record(StepResult("Background jobs", status, "; ".join([message, *notes])))
        if not self._ask(
            f"Install and start background jobs that run at login: {', '.join(to_install)}?", True
        ):
            return self._record(
                StepResult(
                    "Background jobs",
                    "todo",
                    "; ".join([f"not installed: {', '.join(to_install)}", *notes]),
                    f"{h.cli} launchd install {' '.join(to_install)}",
                )
            )
        failed = [j for j in to_install if not self.act.install_job(j)]
        done = [j for j in to_install if j not in failed]
        parts = [f"installed {', '.join(done)}"] if done else []
        if failed:
            parts.append(f"failed: {', '.join(failed)}")
        status = "failed" if failed else ("todo" if waiting else "did")
        return self._record(StepResult("Background jobs", status, "; ".join(parts + notes)))

    def _job_readiness(self, s: Settings) -> tuple[list[str], dict[str, str]]:
        """Jobs that can be installed now, and why the others can't yet."""
        ready = ["sync"]
        waiting: dict[str, str] = {}
        if (self.host.repo / "web" / "build" / "200.html").is_file():
            ready.append("web")
        else:
            waiting["web"] = "build the dashboard first"
        missing = s.http_settings_missing()
        if missing:
            waiting["mcp"] = f"needs {', '.join(missing)} in .env"
        else:
            ready.append("mcp")
        if (self.host.home / ".cloudflared" / "config.yml").is_file():
            ready.append("tunnel")
        else:
            waiting["tunnel"] = "needs ~/.cloudflared/config.yml (docs/cloudflare.md)"
        return ready, waiting

    def phone_steps(self) -> None:
        """Print what's left for phone access, with this install's values filled in."""
        s = self.act.settings()
        host = s.mcp_public_host or "mcp.<your-domain>"
        status = {r.step: r.status for r in self.results}
        if status.get("Phone settings") == "done" and status.get("Background jobs") == "done":
            self.ui.echo(f"\nPhone access is set up. Claude connector: https://{host}/mcp")
            return
        lines = ["", "Phone access: Claude through Cloudflare, the dashboard through Tailscale."]
        if self.host.platform == "docker":
            lines += [
                f"  Claude: tunnel config from deploy/cloudflared/config.docker.example.yml, "
                f"hostname {host}; connector URL https://{host}/mcp",
                "  Dashboard: set TS_AUTHKEY in .env, then "
                f"`{COMPOSE} --profile dashboard up -d` (docs/docker.md §6)",
            ]
        else:
            tailnet = s.dashboard_hosts.split(",")[0].strip() or "<this-mac>.<tailnet>.ts.net"
            lines += [
                "  Claude (docs/cloudflare.md):",
                "    cloudflared tunnel login",
                "    cloudflared tunnel create finance",
                f"    cloudflared tunnel route dns finance {host}",
                "    cp deploy/cloudflared/config.example.yml ~/.cloudflared/config.yml"
                f"   # hostname {host} → http://127.0.0.1:{MCP_PORT}",
                f"    Access app for {host}: allow {s.mcp_allowed_emails or 'your email'} only, "
                "Managed OAuth on, Claude's two callback URLs",
                f"    claude.ai → Settings → Connectors → Add custom connector: https://{host}/mcp",
                "  Dashboard (docs/tailscale.md):",
                f"    tailscale serve --bg http://127.0.0.1:{WEB_PORT}",
                f"    open https://{tailnet} on the phone → Share → Add to Home Screen",
                "    never `tailscale funnel`: that would make it public",
            ]
        for line in lines:
            self.ui.echo(line)

    # --- the whole run ----------------------------------------------------------

    def run(self) -> list[StepResult]:
        """Every step in order. A failed prerequisite stops the run."""
        mode = " (check only: nothing will be changed)" if self.check else ""
        self.ui.echo(f"Personal finance setup{mode}. Safe to re-run: done steps are skipped.\n")
        if self.prerequisites().status == "failed":
            return self.results
        for step in (
            self.settings,
            self.keys,
            self.database,
            self.dashboard,
            self.bank,
            self.first_sync,
            self.phone_settings,
            self.jobs,
        ):
            step()
        self.phone_steps()
        left = [r for r in self.results if r.status in ("todo", "failed")]
        self.ui.echo(
            "\nAll set."
            if not left
            else f"\n{len(left)} step(s) left. Run `sync.cli setup` again any time."
        )
        return self.results


def _valid_zone(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return "/" in name or name == "UTC"


_LINE = re.compile(r"^\s*#?\s*([A-Z_][A-Z0-9_]*)\s*=")


def env_keys_set(path: Path) -> set[str]:
    """Settings a .env file sets on an active (uncommented) line."""
    if not path.is_file():
        return set()
    found = set()
    for line in path.read_text().splitlines():
        m = _LINE.match(line)
        if m and not line.lstrip().startswith("#"):
            found.add(m.group(1))
    return found


def update_env_file(path: Path, values: Mapping[str, str]) -> None:
    """Set ``values`` in a .env file, keeping every other line (and comments) as it was.

    An existing ``KEY=`` line is replaced; else a commented ``# KEY=`` example
    line is; else the setting is appended. Only the wizard's own settings
    (``ENV_KEYS``) can be written: never a secret.
    """
    unknown = set(values) - ENV_KEYS
    if unknown:
        raise ValueError(f"the wizard doesn't write {', '.join(sorted(unknown))}")
    for value in values.values():
        if "\n" in value or "\r" in value:
            raise ValueError("a setting can't contain a line break")
    lines = path.read_text().splitlines() if path.exists() else []
    remaining = dict(values)
    for active in (True, False):  # real settings first, then commented examples
        for i, line in enumerate(lines):
            m = _LINE.match(line)
            if not m or m.group(1) not in remaining:
                continue
            if active == line.lstrip().startswith("#"):
                continue
            lines[i] = f"{m.group(1)}={remaining.pop(m.group(1))}"
    lines += [f"{k}={v}" for k, v in remaining.items()]
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o600)


def tailnet_name(which: Callable[[str], str | None] = shutil.which) -> str | None:
    """This machine's tailnet name from the Tailscale CLI, or None."""
    exe = which("tailscale") or (TAILSCALE_APP if Path(TAILSCALE_APP).is_file() else None)
    if exe is None:
        return None
    try:
        out = subprocess.run(  # noqa: S603 (fixed arguments)
            [exe, "status", "--json", "--peers=false"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        name = json.loads(out.stdout).get("Self", {}).get("DNSName", "")
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return None
    return str(name).rstrip(".") or None
