"""Demo mode (CLAUDE.md §11): deterministic invented data, never real data."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, text

import demo.__main__ as runner
from db.models import Alert
from db.queries.spending import subscription_changes
from db.queries.transfers import review_queue
from db.session import make_engine, make_session_factory
from demo.seed import DemoError, build_demo_db, history_start, is_demo_database

ZONE = ZoneInfo("America/Los_Angeles")
DAY = dt.date(2026, 12, 6)


def _dump(path: Path) -> list[tuple[object, ...]]:
    con = sqlite3.connect(path)
    try:
        return (
            con.execute(
                "SELECT plaid_transaction_id, account_id, date, amount_cents, raw_name, kind "
                "FROM transactions ORDER BY id"
            ).fetchall()
            + con.execute(
                "SELECT account_id, date, current_cents FROM balance_snapshots ORDER BY 1, 2"
            ).fetchall()
        )
    finally:
        con.close()


def test_same_day_same_data(tmp_path: Path) -> None:
    a, b = tmp_path / "a" / "demo.db", tmp_path / "b" / "demo.db"
    a.parent.mkdir()
    b.parent.mkdir()
    build_demo_db(a, DAY, ZONE)
    build_demo_db(b, DAY, ZONE)
    assert _dump(a) == _dump(b)
    assert len(_dump(a)) > 1000


def test_history_is_24_months() -> None:
    assert history_start(DAY) == dt.date(2025, 1, 1)
    assert history_start(dt.date(2028, 2, 29)) == dt.date(2026, 3, 1)


# Month ends, month starts, a leap day, a new year: every case still shows up.
@pytest.mark.parametrize(
    "day",
    [DAY, dt.date(2027, 1, 1), dt.date(2027, 3, 31), dt.date(2028, 2, 29), dt.date(2027, 8, 15)],
)
def test_every_demo_case_shows_up(tmp_path: Path, day: dt.date) -> None:
    url = build_demo_db(tmp_path / "demo.db", day, ZONE)
    engine = make_engine(url, read_only=True)
    try:
        with make_session_factory(engine)() as s:
            queue = review_queue(s, day)
            assert queue.counts == {"possible_pair": 1, "one_sided": 2}
            assert {c.kind for c in subscription_changes(s, day)} == {"new", "price_up", "stopped"}
            assert s.scalars(select(Alert).where(Alert.dismissed_at.is_(None))).all() == []
            rules = set(s.scalars(text("SELECT DISTINCT rule FROM transfer_links")))
            assert rules == {
                "brokerage",
                "card_payment",
                "card_payment_one_sided",
                "internal",
                "p2p",
                "p2p_cashout_before_history",
                "p2p_funding",
            }
            negative = s.scalar(
                text(
                    "SELECT COUNT(*) FROM balance_snapshots b JOIN accounts a "
                    "ON a.id = b.account_id WHERE a.type = 'depository' AND current_cents < 0"
                )
            )
            assert negative == 0
            last = s.scalar(text("SELECT MAX(date) FROM transactions"))
            assert dt.date.fromisoformat(str(last)) <= day
            envs = set(s.scalars(text("SELECT DISTINCT plaid_env FROM items")))
            assert envs == {"sandbox"}
    finally:
        engine.dispose()
    assert is_demo_database(tmp_path / "demo.db")


def test_only_a_file_named_demo_db(tmp_path: Path) -> None:
    for name in ("finance.db", "sandbox.db", "demo.sqlite"):
        with pytest.raises(DemoError, match=r"must be named demo\.db"):
            build_demo_db(tmp_path / name, DAY, ZONE)
    assert list(tmp_path.iterdir()) == []


def test_never_replaces_real_data(tmp_path: Path) -> None:
    target = tmp_path / "demo.db"
    con = sqlite3.connect(target)
    con.execute("CREATE TABLE items (plaid_item_id TEXT, plaid_env TEXT)")
    con.execute("INSERT INTO items VALUES ('item_real', 'production')")
    con.commit()
    con.close()
    before = target.read_bytes()
    with pytest.raises(DemoError, match="already exists"):
        build_demo_db(target, DAY, ZONE)
    with pytest.raises(DemoError, match="not a demo database"):
        build_demo_db(target, DAY, ZONE, replace=True)
    assert target.read_bytes() == before


def test_not_a_database_is_not_replaced(tmp_path: Path) -> None:
    target = tmp_path / "demo.db"
    target.write_text("hello")
    with pytest.raises(DemoError, match="not a demo database"):
        build_demo_db(target, DAY, ZONE, replace=True)
    assert target.read_text() == "hello"


def test_rebuilds_its_own_database(tmp_path: Path) -> None:
    target = tmp_path / "demo.db"
    build_demo_db(target, dt.date(2026, 10, 1), ZONE)
    build_demo_db(target, DAY, ZONE, replace=True)
    con = sqlite3.connect(target)
    try:
        assert con.execute("SELECT MAX(date) FROM balance_snapshots").fetchone()[0] == "2026-12-06"
    finally:
        con.close()


@pytest.fixture
def demo_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "demo.db"
    monkeypatch.setattr(runner, "DEMO_DB", target)
    # Recorded so the runner's os.environ.update is undone after the test.
    for name, value in runner.demo_env(target).items():
        monkeypatch.setenv(name, value)
    return target


def test_runner_builds_and_prints_config(
    demo_target: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert runner.main(["--no-serve", "--date", "2026-12-06"]) == 0
    assert is_demo_database(demo_target)
    out = capsys.readouterr().out
    config = json.loads(out[out.index("{") :])
    server = config["mcpServers"]["finance-demo"]
    assert server["args"][-3:] == ["-m", "mcp_server", "--stdio"]  # stdio only, never --http
    assert server["env"] == {
        "APP_MODE": "demo",
        "PLAID_ENV": "sandbox",
        "DATABASE_URL": f"sqlite:///{demo_target}",
    }


def test_runner_refuses_a_real_database(
    demo_target: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    con = sqlite3.connect(demo_target)
    con.execute("CREATE TABLE items (plaid_item_id TEXT, plaid_env TEXT)")
    con.execute("INSERT INTO items VALUES ('item_real', 'production')")
    con.commit()
    con.close()
    with pytest.raises(SystemExit) as exc:
        runner.main(["--no-serve", "--date", "2026-12-06"])
    assert exc.value.code == 2
    assert "not a demo database" in capsys.readouterr().err


def test_runner_settings_overrule_dotenv(
    demo_target: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An owner's .env pointing at real data doesn't leak into the demo.
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "APP_MODE=real\nPLAID_ENV=production\nDATABASE_URL=sqlite:///finance.db\n"
    )
    assert runner.main(["--no-serve", "--date", "2026-12-06"]) == 0
    assert not (tmp_path / "finance.db").exists()
    assert is_demo_database(demo_target)


def test_web_build_skipped_without_node(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import api.__main__ as api_main

    monkeypatch.setattr(api_main, "WEB_DIR", tmp_path / "missing")
    monkeypatch.setattr(runner, "_pnpm", lambda: None)
    assert runner.ensure_web(build=True) is None
