from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from common import config
from common.config import AppMode, PlaidEnv, Settings, month_start


def make(**kw: object) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[call-arg]


def test_defaults() -> None:
    s = make()
    assert s.app_mode is AppMode.REAL
    assert s.plaid_env is PlaidEnv.SANDBOX
    assert s.tz == "America/Los_Angeles"
    assert s.dev_sql_tool is False


def test_bad_timezone_rejected() -> None:
    with pytest.raises(ValidationError):
        make(tz="Not/AZone")


def test_real_mode_refuses_demo_db() -> None:
    with pytest.raises(ValidationError, match=r"demo\.db"):
        make(database_url="sqlite:///demo.db")


def test_demo_mode_requires_sandbox() -> None:
    with pytest.raises(ValidationError, match="sandbox"):
        make(app_mode="demo", plaid_env="production", database_url="sqlite:///demo.db")


def test_demo_mode_requires_demo_db() -> None:
    with pytest.raises(ValidationError, match=r"demo\.db"):
        make(app_mode="demo", database_url="sqlite:///other.db")


def test_demo_mode_valid() -> None:
    s = make(app_mode="demo", database_url="sqlite:///demo.db")
    assert s.app_mode is AppMode.DEMO


def test_today_local_uses_owner_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    # 2026-12-01 05:00 UTC is still 2026-11-30 in Los Angeles.
    fixed = datetime(2026, 12, 1, 5, 0, tzinfo=UTC)

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[no-untyped-def,override]
            return fixed.astimezone(tz)

    monkeypatch.setattr(config, "datetime", FakeDatetime)
    assert config.today_local(make()) == date(2026, 11, 30)


def test_month_start() -> None:
    assert month_start(date(2026, 11, 30)) == date(2026, 11, 1)


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        ({}, "sqlite:///sandbox.db"),
        ({"plaid_env": "production"}, "sqlite:///finance.db"),
        ({"app_mode": "demo"}, "sqlite:///demo.db"),
        (
            {"plaid_env": "production", "database_url": "sqlite:////data/x.db"},
            "sqlite:////data/x.db",
        ),
    ],
)
def test_default_database_follows_environment(kw: dict[str, str], expected: str) -> None:
    assert make(**kw).database_url == expected


@pytest.mark.parametrize(
    "kw",
    [
        {"plaid_env": "production", "database_url": "sqlite:///sandbox.db"},
        {"plaid_env": "production", "database_url": "sqlite:////abs/path/demo.db"},
        {"plaid_env": "sandbox", "database_url": "sqlite:///finance.db"},
    ],
)
def test_real_and_test_data_never_share_a_file(kw: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        make(**kw)


def test_item_cap_defaults_to_trial() -> None:
    assert make().plaid_item_cap == 10
    assert make(plaid_item_cap=0).plaid_item_cap == 0
