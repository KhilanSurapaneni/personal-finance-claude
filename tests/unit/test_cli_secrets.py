from typing import ClassVar

import pytest
from typer.testing import CliRunner

from sync import cli, secrets
from sync.cli import app
from sync.plaid_client import PlaidError

runner = CliRunner()
SECRET = "0123456789abcdef0123456789abcd"  # pragma: allowlist secret  # gitleaks:allow
CLIENT_ID = "5f3c2a1b0e9d8c7b6a5f4e3d"  # pragma: allowlist secret


def test_set_plaid_stores_and_never_echoes_values() -> None:
    result = runner.invoke(
        app,
        ["secrets", "set-plaid", "--env", "sandbox"],
        input=f"{CLIENT_ID}\n{SECRET}\n",
    )
    assert result.exit_code == 0, result.output
    assert SECRET not in result.output
    assert secrets.has_plaid_credentials(secrets.PlaidEnv.SANDBOX)


def test_status_reports_without_values() -> None:
    secrets.set_plaid_credentials(CLIENT_ID, SECRET, secrets.PlaidEnv.SANDBOX)
    result = runner.invoke(app, ["secrets", "status"])
    assert result.exit_code == 0
    assert "sandbox    credentials: set" in result.output
    assert "production credentials: missing" in result.output
    assert SECRET not in result.output


class _FakeClient:
    fail_envs: ClassVar[set[str]] = set()

    def __init__(self, env: secrets.PlaidEnv, _creds: object) -> None:
        self.env = env

    def create_link_token(self, client_user_id: str) -> str:
        if self.env.value in self.fail_envs:
            raise PlaidError("INVALID_INPUT", "INVALID_API_KEYS", "req1", 400)
        return "link-sandbox-x"


def test_verify_reports_each_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "PlaidClient", _FakeClient)
    _FakeClient.fail_envs = {"production"}
    for env in secrets.PlaidEnv:
        secrets.set_plaid_credentials(CLIENT_ID, SECRET, env)
    result = runner.invoke(app, ["secrets", "verify"])
    assert result.exit_code == 1
    assert "sandbox    OK" in result.output
    assert "production FAILED: INVALID_INPUT/INVALID_API_KEYS" in result.output
    assert SECRET not in result.output


def test_verify_skips_missing_and_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "PlaidClient", _FakeClient)
    _FakeClient.fail_envs = set()
    secrets.set_plaid_credentials(CLIENT_ID, SECRET, secrets.PlaidEnv.SANDBOX)
    result = runner.invoke(app, ["secrets", "verify"])
    assert result.exit_code == 0, result.output
    assert "production skipped" in result.output


def test_sync_command_reports_results(monkeypatch: pytest.MonkeyPatch) -> None:
    from sync.worker import SyncResult

    secrets.set_plaid_credentials(CLIENT_ID, SECRET, secrets.PlaidEnv.SANDBOX)
    monkeypatch.setattr(cli, "_ready_db", lambda: None)
    monkeypatch.setattr(cli, "get_engine", lambda: None)
    monkeypatch.setattr(cli, "make_session_factory", lambda _e: None)
    monkeypatch.setattr(
        cli,
        "sync_all",
        lambda *_a, **_k: [
            SyncResult(item_id=1, added=3, snapshots=2),
            SyncResult(item_id=2, error="ITEM_LOGIN_REQUIRED"),
        ],
    )
    result = runner.invoke(app, ["sync"])
    assert result.exit_code == 1
    assert "item 1: OK  +3 new" in result.output
    assert "item 2: FAILED (ITEM_LOGIN_REQUIRED)" in result.output


def test_database_locked_to_owner(tmp_path: object) -> None:
    import os
    import stat
    from pathlib import Path

    db = Path(str(tmp_path)) / "finance.db"
    for suffix in ("", "-wal"):
        Path(f"{db}{suffix}").write_text("")
        os.chmod(f"{db}{suffix}", 0o644)
    cli._lock_down_sqlite(f"sqlite:///{db}")
    for suffix in ("", "-wal"):
        assert stat.S_IMODE(os.stat(f"{db}{suffix}").st_mode) == 0o600
