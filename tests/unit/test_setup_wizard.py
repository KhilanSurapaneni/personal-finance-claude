"""The first-run wizard (Phase 6a, chunk 47): safe to re-run, asks before changing anything."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from typer.testing import CliRunner

from common.config import PlaidEnv, Settings
from db.queries.setup import DOCKER_LINK
from sync import cli
from sync.setup_wizard import Actions, Host, StepResult, Ui, Wizard, update_env_file

SECRET = "0123456789abcdef0123456789abcd"  # pragma: allowlist secret  # gitleaks:allow
CLIENT_ID = "5f3c2a1b0e9d8c7b6a5f4e3d"  # pragma: allowlist secret
EXAMPLE = """# Example settings
APP_MODE=real
PLAID_ENV=sandbox
TZ=America/Los_Angeles
# MCP_PUBLIC_HOST=finance.example.com
# DASHBOARD_HOSTS=my-mac.tail1234.ts.net
"""


@dataclass
class Owner:
    """Scripted answers. ``confirm`` answers default to yes; prompts to the default."""

    answers: dict[str, str] = field(default_factory=dict)  # prompt text fragment -> answer
    decline: tuple[str, ...] = ()  # confirm text fragments answered "no"
    accept: tuple[str, ...] = ()  # confirm text fragments answered "yes" despite a "no" default
    no_questions: bool = False
    asked: list[str] = field(default_factory=list)
    out: list[str] = field(default_factory=list)

    def confirm(self, text: str, default: bool) -> bool:
        assert not self.no_questions, f"asked: {text}"
        self.asked.append(text)
        if any(d in text for d in self.decline):
            return False
        if any(a in text for a in self.accept):
            return True
        return default

    def prompt(self, text: str, default: str, hide: bool) -> str:
        assert not self.no_questions, f"asked: {text}"
        self.asked.append(text)
        return next((v for k, v in self.answers.items() if k in text), default)

    def ui(self) -> Ui:
        return Ui(self.confirm, self.prompt, self.out.append)

    @property
    def text(self) -> str:
        return "\n".join(self.out)


@dataclass
class World:
    """A fake install: what the actions see and change."""

    repo: Path
    home: Path
    keys: set[PlaidEnv] = field(default_factory=set)
    keys_ok: bool = True
    db_ready: bool = False
    linked: int = 0
    synced: int = 0
    loaded: set[str] = field(default_factory=set)
    calls: list[str] = field(default_factory=list)
    frozen: bool = False  # check mode: any change fails the test

    def _change(self, what: str) -> None:
        assert not self.frozen, f"changed {what} in check mode"
        self.calls.append(what)

    def settings(self) -> Settings:
        return Settings(_env_file=self.repo / ".env")  # type: ignore[call-arg]

    def store_keys(self, env: PlaidEnv, client_id: str, secret: str) -> None:
        assert (client_id, secret) == (CLIENT_ID, SECRET)
        self._change("store_keys")
        self.keys.add(env)

    def ready_db(self) -> None:
        self._change("ready_db")
        self.db_ready = True

    def link(self) -> None:
        self._change("link")
        self.linked = 1

    def first_sync(self) -> bool:
        self._change("sync")
        self.synced = self.linked
        return True

    def build_web(self, pnpm: list[str]) -> bool:
        self._change("build_web")
        built = self.repo / "web" / "build"
        built.mkdir(parents=True)
        (built / "200.html").write_text("<html></html>")
        return True

    def install_job(self, job: str) -> bool:
        self._change(f"install:{job}")
        self.loaded.add(job)
        return True

    def actions(self) -> Actions:
        return Actions(
            settings=self.settings,
            store_label=lambda: "the test store",
            has_keys=lambda env: env in self.keys,
            store_keys=self.store_keys,
            verify_keys=lambda env: None if self.keys_ok else "INVALID_INPUT/INVALID_API_KEYS",
            ready_db=self.ready_db,
            counts=lambda: (self.linked, self.synced),
            link=self.link,
            first_sync=self.first_sync,
            build_web=self.build_web,
            job_loaded=lambda job: job in self.loaded,
            install_job=self.install_job,
            tailnet_name=lambda: "my-mac.tail1234.ts.net.",
        )


def _tools(*names: str) -> Callable[[str], str | None]:
    return lambda name: f"/usr/bin/{name}" if name in names else None


@pytest.fixture
def world(tmp_path: Path) -> World:
    repo, home = tmp_path / "repo", tmp_path / "home"
    repo.mkdir()
    home.mkdir()
    (repo / ".env.example").write_text(EXAMPLE)
    return World(repo, home)


def _host(world: World, system: str = "Darwin", container: bool = False,
          python: tuple[int, int] = (3, 12)) -> Host:  # fmt: skip
    return Host(system, container, python, world.repo, world.home,
                which=_tools("uv", "launchctl", "pnpm"))  # fmt: skip


def _run(world: World, owner: Owner, *, check: bool = False, **host: object) -> list[StepResult]:
    wizard = Wizard(owner.ui(), _host(world, **host), world.actions(), check=check)  # type: ignore[arg-type]
    return wizard.run()


def _by_step(results: list[StepResult]) -> dict[str, StepResult]:
    return {r.step: r for r in results}


def test_first_run_on_a_mac(world: World) -> None:
    owner = Owner(
        answers={"Plaid environment": "production", "client_id": CLIENT_ID, "secret": SECRET}
    )
    steps = _by_step(_run(world, owner))
    assert {k: v.status for k, v in steps.items()} == {
        "Prerequisites": "done",
        "Settings": "did",
        "Plaid keys": "did",
        "Database": "done",
        "Dashboard": "did",
        "First bank": "did",
        "First sync": "did",
        "Phone settings": "todo",  # declined by default: it can wait
        "Background jobs": "todo",  # sync and web installed; mcp and tunnel need settings
    }
    assert "PLAID_ENV=production" in (world.repo / ".env").read_text()
    assert (world.repo / ".env").stat().st_mode & 0o777 == 0o600
    assert world.calls == [
        "store_keys", "ready_db", "build_web", "link", "sync", "install:sync", "install:web",
    ]  # fmt: skip
    assert "Plaid accepted them" in steps["Plaid keys"].message
    jobs = steps["Background jobs"].message
    assert "installed sync, web" in jobs and "mcp: needs" in jobs and "tunnel: needs" in jobs
    assert SECRET not in owner.text and CLIENT_ID not in owner.text  # never echoed
    assert "cloudflared tunnel create finance" in owner.text
    assert "tailscale serve --bg http://127.0.0.1:8766" in owner.text


def test_rerun_asks_nothing_when_everything_is_done(world: World) -> None:
    update_env_file(world.repo / ".env", {
        "PLAID_ENV": "production", "TZ": "America/Chicago", "MCP_PUBLIC_HOST": "mcp.example.com",
        "CF_ACCESS_TEAM_DOMAIN": "team.cloudflareaccess.com", "CF_ACCESS_AUD": "aud123",
        "MCP_ALLOWED_EMAILS": "owner@example.com", "DASHBOARD_HOSTS": "my-mac.tail1234.ts.net",
    })  # fmt: skip
    (world.repo / "web" / "build").mkdir(parents=True)
    (world.repo / "web" / "build" / "200.html").write_text("x")
    (world.home / ".cloudflared").mkdir()
    (world.home / ".cloudflared" / "config.yml").write_text("tunnel: x\n")
    world.keys = {PlaidEnv.PRODUCTION}
    world.linked = world.synced = 2
    world.loaded = {"sync", "web", "mcp", "tunnel"}
    owner = Owner(no_questions=True)
    wizard = Wizard(owner.ui(), _host(world), world.actions(), check=False)
    order = (wizard.prerequisites, wizard.settings, wizard.keys, wizard.dashboard, wizard.bank,
             wizard.first_sync, wizard.phone_settings, wizard.jobs)  # fmt: skip
    steps = [step() for step in order]
    wizard.phone_steps()
    assert "cloudflared tunnel create" not in owner.text  # nothing left to explain
    assert [s.status for s in steps] == ["done"] * 8
    assert world.calls == []
    wizard.phone_steps()
    assert "https://mcp.example.com/mcp" in owner.text


def test_settings_asks_only_for_what_env_lacks(world: World) -> None:
    (world.repo / ".env").write_text("PLAID_ENV=production\n# TZ=America/Los_Angeles\n")
    owner = Owner(answers={"time zone": "America/Chicago"})
    result = Wizard(owner.ui(), _host(world), world.actions()).settings()
    assert result.status == "did"
    assert [q for q in owner.asked if "Plaid environment" in q] == []
    assert (
        world.repo / ".env"
    ).read_text() == "PLAID_ENV=production\nTZ=America/Chicago\n"  # pragma: allowlist secret


def test_check_mode_changes_nothing(world: World) -> None:
    world.frozen = True
    owner = Owner(no_questions=True)
    steps = _by_step(_run(world, owner, check=True))
    assert not (world.repo / ".env").exists()
    assert steps["Settings"].command == "cp .env.example .env"
    assert steps["Plaid keys"].command == (
        "uv run python -m sync.cli secrets set-plaid --env sandbox"
    )
    assert steps["Database"].status == "skipped"
    assert "check only" in owner.text


def test_sandbox_skips_background_jobs(world: World) -> None:
    world.keys = {PlaidEnv.SANDBOX}
    world.linked = world.synced = 1
    result = Wizard(Owner().ui(), _host(world), world.actions()).jobs()
    assert result.status == "skipped"
    assert result.command == "uv run python -m sync.cli sync"


def test_declining_keeps_the_commands(world: World) -> None:
    owner = Owner(decline=("Store your Plaid", "Build the dashboard", "Install"))
    steps = _by_step(_run(world, owner))
    assert steps["Plaid keys"].status == "todo"
    assert steps["First bank"].status == "skipped"  # no keys, no Link page
    assert steps["Dashboard"].command == "cd web && pnpm install --frozen-lockfile && pnpm build"
    assert world.calls == ["ready_db"]


def test_refused_keys_fail_the_run(world: World) -> None:
    world.keys_ok = False
    owner = Owner(answers={"client_id": CLIENT_ID, "secret": SECRET}, decline=("Open the Plaid",))
    steps = _by_step(_run(world, owner))
    assert steps["Plaid keys"].status == "failed"
    assert "INVALID_API_KEYS" in steps["Plaid keys"].message
    assert SECRET not in owner.text


def test_docker(world: World) -> None:
    world.keys = {PlaidEnv.SANDBOX}
    owner = Owner()
    steps = _by_step(_run(world, owner, system="Linux", container=True))
    assert steps["Prerequisites"].message == "running inside the Docker image"
    assert steps["Settings"].status == "done"
    assert not (world.repo / ".env").exists()  # the host's .env isn't the wizard's to edit
    assert steps["Dashboard"].message == "built into the Docker image"
    assert steps["First bank"].command == DOCKER_LINK
    assert steps["Background jobs"].command == (
        "docker compose --env-file .env -f deploy/docker-compose.yml up -d"
    )
    assert "link" not in world.calls


def test_linux_without_docker(world: World) -> None:
    result = Wizard(Owner().ui(), _host(world, system="Linux"), world.actions()).jobs()
    assert result.status == "todo"
    assert "Docker" in result.message


def test_old_python_stops(world: World) -> None:
    owner = Owner(no_questions=True)
    results = _run(world, owner, python=(3, 11))
    assert [r.status for r in results] == ["failed"]


def test_bad_time_zone_is_asked_again(world: World) -> None:
    answers = iter(["Mars/Olympus", "America/Denver"])
    owner = Owner()
    ui = Ui(
        owner.confirm, lambda t, d, h: next(answers) if "time zone" in t else d, owner.out.append
    )
    Wizard(ui, _host(world), world.actions()).settings()
    assert "TZ=America/Denver" in (world.repo / ".env").read_text()
    assert any("isn't valid" in line for line in owner.out)


def test_phone_settings_saved_to_env(world: World) -> None:
    (world.repo / ".env").write_text(EXAMPLE)
    owner = Owner(
        accept=("phone-access",),
        answers={"Public hostname": "mcp.example.com", "team domain": "team.cloudflareaccess.com",
                 "AUD": "aud123", "Your email": "owner@example.com"},
    )  # fmt: skip
    result = Wizard(owner.ui(), _host(world), world.actions()).phone_settings()
    assert result.status == "did"
    env = (world.repo / ".env").read_text()
    assert "MCP_PUBLIC_HOST=mcp.example.com" in env
    assert "# MCP_PUBLIC_HOST" not in env  # the example line was filled in, not duplicated
    assert "DASHBOARD_HOSTS=my-mac.tail1234.ts.net\n" in env  # detected, trailing dot dropped


# --- .env editing -------------------------------------------------------------------


def test_update_env_file(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("# note\nPLAID_ENV=sandbox\n# TZ=America/Los_Angeles\nOTHER=1\n")
    update_env_file(path, {"PLAID_ENV": "production", "TZ": "Europe/Paris",
                           "DASHBOARD_HOSTS": "box.tail1.ts.net"})  # fmt: skip
    assert path.read_text() == (
        "# note\nPLAID_ENV=production\nTZ=Europe/Paris\nOTHER=1\nDASHBOARD_HOSTS=box.tail1.ts.net\n"
    )
    assert path.stat().st_mode & 0o777 == 0o600


def test_update_env_file_prefers_the_real_line(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("# TZ=America/Los_Angeles\nTZ=UTC\n")
    update_env_file(path, {"TZ": "Asia/Tokyo"})
    assert path.read_text() == "# TZ=America/Los_Angeles\nTZ=Asia/Tokyo\n"


@pytest.mark.parametrize("values", [{"PLAID_SECRET": "x"}, {"CF_ACCESS_AUD": "a\nPLAID_ENV=x"}])
def test_update_env_file_refuses(tmp_path: Path, values: dict[str, str]) -> None:
    path = tmp_path / ".env"
    path.write_text("TZ=UTC\n")
    with pytest.raises(ValueError):
        update_env_file(path, values)
    assert path.read_text() == "TZ=UTC\n"


# --- the CLI command ----------------------------------------------------------------

runner = CliRunner()


def test_cli_needs_the_repo_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(cli.app, ["setup", "--check"])
    assert result.exit_code == 2
    assert "Run this from the repo folder" in result.output


def test_cli_check_on_a_fresh_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".env.example").write_text(EXAMPLE)
    monkeypatch.setattr(cli, "REPO_ROOT", repo)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(cli, "_launchctl", lambda *a: pytest.fail("launchctl in check mode"))
    result = runner.invoke(cli.app, ["setup", "--check"])
    assert result.exit_code == 0, result.output
    assert "check only" in result.output
    assert "Plaid keys: not stored yet" in result.output
    assert sorted(p.name for p in repo.iterdir()) == [".env.example"]  # nothing created
