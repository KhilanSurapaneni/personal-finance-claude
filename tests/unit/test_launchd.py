"""LaunchAgent definition for the background sync."""

from __future__ import annotations

import plistlib
import stat
from pathlib import Path

import pytest

from common.config import Settings
from sync import launchd


def settings(**kw: object) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[call-arg]


def test_production_plist(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    plist = launchd.build_plist(settings(plaid_env="production"), repo, home=tmp_path)
    assert plist["Label"] == "com.finance.sync"
    assert plist["ProgramArguments"][-3:] == ["-m", "sync.cli", "daemon"]
    assert "--directory" in plist["ProgramArguments"]
    env = plist["EnvironmentVariables"]
    assert env["DATABASE_URL"] == f"sqlite:///{(repo / 'finance.db').resolve()}"
    assert env["PLAID_ENV"] == "production"
    assert plist["RunAtLoad"] and plist["KeepAlive"]
    assert plist["StandardErrorPath"].startswith(str(tmp_path))


def test_plist_carries_only_plain_settings(tmp_path: Path) -> None:
    plist = launchd.build_plist(settings(plaid_env="production"), tmp_path, home=tmp_path)
    blob = plistlib.dumps(plist).decode()
    for word in ("secret", "client_id", "access-", "mcp_token"):
        assert word not in blob.lower()


def test_sandbox_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="production"):
        launchd.build_plist(settings(), tmp_path, home=tmp_path)


def test_write_agent_private_and_creates_log_dir(tmp_path: Path) -> None:
    plist = launchd.build_plist(settings(plaid_env="production"), tmp_path, home=tmp_path)
    path = launchd.write_agent(plist, home=tmp_path)
    assert plistlib.loads(path.read_bytes())["Label"] == "com.finance.sync"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert launchd.log_path(tmp_path).parent.is_dir()


def test_absolute_paths_left_alone(tmp_path: Path) -> None:
    s = settings(plaid_env="production", database_url="sqlite:////data/finance.db")
    plist = launchd.build_plist(s, tmp_path, home=tmp_path)
    assert plist["EnvironmentVariables"]["DATABASE_URL"] == "sqlite:////data/finance.db"


def test_install_explains_root_owned_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from typer.testing import CliRunner

    from sync import cli

    monkeypatch.setenv("PLAID_ENV", "production")
    monkeypatch.setattr(cli, "_launchctl", Launchctl())  # nothing loaded yet
    monkeypatch.setattr(launchd, "agent_path", lambda home=None: tmp_path / "LA" / "x.plist")

    def denied(plist: object, home: object = None) -> Path:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(launchd, "write_agent", denied)
    result = CliRunner().invoke(cli.app, ["launchd", "install", "sync"])
    assert result.exit_code == 1
    assert "sudo chown" in result.output and "Traceback" not in result.output


# --- mcp and tunnel jobs ------------------------------------------------------------

ACCESS = {
    "cf_access_team_domain": "team.cloudflareaccess.com",
    "cf_access_aud": "aud",
    "mcp_allowed_emails": "owner@example.com",
    "mcp_public_host": "mcp.example.com",
}


def test_mcp_plist(tmp_path: Path) -> None:
    plist = launchd.build_plist(
        settings(plaid_env="production", **ACCESS), tmp_path, home=tmp_path, service="mcp"
    )
    assert plist["Label"] == "com.finance.mcp"
    assert plist["ProgramArguments"][-4:] == ["mcp_server", "--http", "--port", "8765"]
    assert plist["StandardOutPath"].endswith("personal-finance/mcp.log")
    assert plist["ThrottleInterval"] == 30
    blob = plistlib.dumps(plist).decode()
    assert "aud" not in plist["EnvironmentVariables"].values()  # Access settings stay in .env
    assert "secret" not in blob.lower()


def test_mcp_plist_needs_access_settings(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="CF_ACCESS_AUD"):
        launchd.build_plist(settings(plaid_env="production"), tmp_path, tmp_path, "mcp")


def test_tunnel_plist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launchd, "_which", lambda name: f"/opt/homebrew/bin/{name}")
    config = launchd.tunnel_config(tmp_path)
    config.parent.mkdir()
    config.write_text("tunnel: x\n")
    plist = launchd.build_plist(settings(plaid_env="production"), tmp_path, tmp_path, "tunnel")
    assert plist["Label"] == "com.finance.tunnel"
    assert plist["ProgramArguments"] == [
        "/opt/homebrew/bin/cloudflared",
        "tunnel",
        "--no-autoupdate",
        "--config",
        str(config),
        "run",
    ]
    assert plist["EnvironmentVariables"] == {"PATH": launchd.SYSTEM_PATH}


def test_tunnel_needs_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launchd, "_which", lambda name: name)
    with pytest.raises(ValueError, match="no tunnel config"):
        launchd.build_plist(settings(plaid_env="production"), tmp_path, tmp_path, "tunnel")


def test_unknown_service(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown service"):
        launchd.build_plist(settings(plaid_env="production"), tmp_path, tmp_path, "ftp")


def test_web_plist(tmp_path: Path) -> None:
    build = tmp_path / "web" / "build"
    build.mkdir(parents=True)
    (build / "200.html").write_text("<!doctype html>")
    plist = launchd.build_plist(settings(plaid_env="production"), tmp_path, tmp_path, "web")
    assert plist["Label"] == "com.finance.web"
    assert plist["ProgramArguments"][-3:] == ["api", "--port", "8766"]
    assert plist["StandardOutPath"].endswith("personal-finance/web.log")
    assert "secret" not in plistlib.dumps(plist).decode().lower()


def test_web_needs_a_build(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="pnpm build"):
        launchd.build_plist(settings(plaid_env="production"), tmp_path, tmp_path, "web")


# --- CLI ----------------------------------------------------------------------------


class Launchctl:
    """Fake launchctl: tracks loaded jobs. bootout takes ``linger`` polls to finish."""

    def __init__(self, loaded: set[str] | None = None, linger: int = 0) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.loaded = set(loaded or ())
        self.linger = linger
        self._stopping: dict[str, int] = {}

    def __call__(self, *args: str) -> object:
        import subprocess

        self.calls.append(args)
        code = 0
        if args[0] == "bootout":
            self._stopping[args[1]] = self.linger
        elif args[0] == "bootstrap":
            self.loaded.add(args[1] + "/" + Path(args[2]).stem)
        elif args[0] == "print":
            target = args[1]
            if target in self._stopping:
                if self._stopping[target] > 0:
                    self._stopping[target] -= 1
                else:
                    self.loaded.discard(target)
                    del self._stopping[target]
            code = 0 if target in self.loaded else 113
        return subprocess.CompletedProcess(args, code, stdout="state = running\n", stderr="")


@pytest.fixture
def fake_jobs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Launchctl:
    from sync import cli

    ctl = Launchctl()
    monkeypatch.setattr(cli, "_launchctl", ctl)
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    monkeypatch.setattr(cli, "_port_in_use", lambda port: False)
    monkeypatch.setattr(
        launchd,
        "build_plist",
        lambda s, repo, home=None, service="sync": {"Label": launchd.LABELS[service]},
    )
    monkeypatch.setattr(
        launchd, "write_agent", lambda plist, home=None: tmp_path / f"{plist['Label']}.plist"
    )
    return ctl


def _invoke(*args: str) -> object:
    from typer.testing import CliRunner

    from sync import cli

    return CliRunner().invoke(cli.app, ["launchd", *args])


def test_install_all_four_in_order(fake_jobs: Launchctl) -> None:
    result = _invoke("install")
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    started = [c[2] for c in fake_jobs.calls if c[0] == "bootstrap"]
    assert [Path(p).stem for p in started] == [
        "com.finance.sync",
        "com.finance.mcp",
        "com.finance.tunnel",
        "com.finance.web",
    ]


@pytest.mark.parametrize(("job", "port"), [("mcp", 8765), ("web", 8766)])
def test_install_refuses_while_port_busy(
    fake_jobs: Launchctl, monkeypatch: pytest.MonkeyPatch, job: str, port: int
) -> None:
    from sync import cli

    monkeypatch.setattr(cli, "_port_in_use", lambda p: p == port)
    result = _invoke("install", job)
    assert result.exit_code == 1
    assert f"already using 127.0.0.1:{port}" in result.output  # type: ignore[attr-defined]
    assert not [c for c in fake_jobs.calls if c[0] == "bootstrap"]


def test_uninstall_only_named_job(fake_jobs: Launchctl) -> None:
    result = _invoke("uninstall", "tunnel")
    assert result.exit_code == 0
    assert [c for c in fake_jobs.calls if c[0] == "bootout"] == [
        ("bootout", f"gui/{__import__('os').getuid()}/com.finance.tunnel")
    ]


def test_unknown_job_name(fake_jobs: Launchctl) -> None:
    result = _invoke("install", "ftp")
    assert result.exit_code == 2 and "Unknown job" in result.output  # type: ignore[attr-defined]


def test_reinstall_waits_for_old_copy_to_stop(fake_jobs: Launchctl) -> None:
    uid = __import__("os").getuid()
    fake_jobs.loaded = {f"gui/{uid}/com.finance.tunnel"}
    fake_jobs.linger = 3  # still shutting down for three polls after bootout
    result = _invoke("install", "tunnel")
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    kinds = [c[0] for c in fake_jobs.calls]
    assert kinds.index("bootstrap") > kinds.index("bootout")
    polls_after_bootout = kinds[kinds.index("bootout") : kinds.index("bootstrap")].count("print")
    assert polls_after_bootout >= 4  # waited until it was really gone


def test_status_lists_each_job(fake_jobs: Launchctl) -> None:
    uid = __import__("os").getuid()
    fake_jobs.loaded = {f"gui/{uid}/com.finance.{j}" for j in ("sync", "mcp", "tunnel")}
    result = _invoke("status", "--lines", "0")
    out = result.output  # type: ignore[attr-defined]
    for job in ("sync", "mcp", "tunnel"):
        assert f"{job}: loaded (state = running)" in out
