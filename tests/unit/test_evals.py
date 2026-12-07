"""The golden-eval runner: path lookup, comparison, statuses, and the fixture set."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from evals import run_evals as ev
from evals.fixture import NOW, build_fixture_db

DATA: dict[str, Any] = {
    "a": {"b": 1.5},
    "months": [{"month": "2026-09", "x": 1}, {"month": "2026-10", "x": 2}],
    "dupes": [{"k": 1}, {"k": 1}],
}


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("a.b", 1.5),
        ("months[0].x", 1),
        ("months[-1].month", "2026-10"),
        ("months[month=2026-10].x", 2),
    ],
)
def test_resolve(path: str, expected: Any) -> None:
    assert ev.resolve(DATA, path) == expected


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("a.c", "no key"),
        ("months[5]", "no item"),
        ("months[month=2027-01]", "matched 0"),
        ("dupes[k=1]", "matched 2"),
        ("a[0]", "needs a list"),
    ],
)
def test_resolve_errors(path: str, message: str) -> None:
    with pytest.raises(ev.PathError, match=message):
        ev.resolve(DATA, path)


def test_matches_tolerance_and_types() -> None:
    assert ev.matches(100.01, 100.0)
    assert not ev.matches(100.02, 100.0)  # just outside the default $0.01
    assert ev.matches(101.0, 100.0, tolerance=1.0)
    assert not ev.matches(True, 1)  # booleans are not numbers
    assert ev.matches([], []) and not ev.matches("spend", "refund")


@pytest.fixture(scope="module")
def fixture_env(tmp_path_factory: pytest.TempPathFactory) -> ev.ToolEnv:
    url = build_fixture_db(tmp_path_factory.mktemp("evals") / "evals.db")
    return ev._env(url, NOW, categories=False)


def test_statuses(fixture_env: ev.ToolEnv) -> None:
    questions = [
        {
            "id": "q",
            "tool": "get_overview",
            "checks": [
                {"path": "balances.cash_usd", "expect": 17100.0},
                {"path": "balances.cash_usd", "expect": 1.0},
                {"path": "balances.cash_usd", "expect": None},
                {"path": "balances.nope", "expect": 1},
            ],
        },
        {"id": "bad", "tool": "cash_flow", "args": {"months": 0}, "checks": []},
    ]
    results = ev.run_questions(fixture_env, questions)
    assert [r.status for r in results] == ["pass", "fail", "todo", "fail", "fail"]
    assert results[2].actual == 17100.0
    assert "tool error" in results[-1].detail
    assert ev.report(results) == 1


def test_checked_in_golden_set_passes() -> None:
    results = ev.run_fixture()
    failures = [r for r in results if r.status != "pass"]
    assert not failures, failures
    assert len({r.question_id for r in results}) >= 15


def test_fixture_refuses_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "x.db"
    target.write_text("")
    with pytest.raises(FileExistsError):
        build_fixture_db(target)


def test_now_needs_offset(tmp_path: Path) -> None:
    f = tmp_path / "q.yaml"
    f.write_text('now: "2026-11-20T10:00:00"\nquestions: []\n')
    with pytest.raises(ValueError, match="UTC offset"):
        ev.load_questions(f)


def test_real_needs_owner_file(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="git-ignored"):
        ev.run_real(tmp_path / "missing.yaml")


def test_checked_in_demo_set_passes() -> None:
    results = ev.run_demo()
    failures = [r for r in results if r.status != "pass"]
    assert not failures, failures
    assert len({r.question_id for r in results}) >= 12


def test_demo_set_needs_a_pinned_day(tmp_path: Path) -> None:
    f = tmp_path / "q.yaml"
    f.write_text("questions: []\n")
    with pytest.raises(SystemExit, match="pinned"):
        ev.run_demo(f)
