"""Golden evals: check what the MCP tools return against known answers (CLAUDE.md §10).

    uv run python -m evals.run_evals            # fixture set (fake data, runs in CI)
    uv run python -m evals.run_evals --demo     # demo set, on demo/seed.py data (runs in CI)
    uv run python -m evals.run_evals --real     # your set against DATABASE_URL (finance.db)

Each question calls a tool through the real MCP server (same names, arguments
and validation Claude sees) and compares parts of its result to expected
values. This checks the numbers, not Claude's wording.

Question file format (YAML)::

    now: "2026-11-20T10:00:00-08:00"   # optional: pins "today" (fixture set does)
    questions:
      - id: oct_spend
        question: What did I spend in October?
        tool: cash_flow
        args: {months: 3}
        checks:
          - path: months[month=2026-10].net_spend_usd
            expect: 1995.49
            tolerance: 0.01           # optional, numbers only (default 0.01)

``path`` is dotted keys; ``[2]`` / ``[-1]`` index a list and ``[key=value]``
picks the list item whose ``key`` equals ``value``. A check with
``expect: null`` is reported as "needs a value" (for the owner to fill in from
a statement) and doesn't fail the run.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml
from mcp.server.mcpserver.exceptions import ToolError

from common.config import get_settings, now_local
from db.migrate import check_views, is_at_head
from db.session import make_engine, make_profile_engine, make_session_factory
from evals.fixture import build_fixture_db
from mcp_server.server import build_server
from mcp_server.tools._common import ToolEnv

EVALS_DIR = Path(__file__).resolve().parent
FIXTURE_QUESTIONS = EVALS_DIR / "golden_questions.yaml"
DEMO_QUESTIONS = EVALS_DIR / "golden_demo.yaml"
REAL_QUESTIONS = EVALS_DIR / "golden_real.yaml"  # git-ignored, owner-maintained
DEFAULT_TOLERANCE = 0.01
DEMO_ZONE = "America/Los_Angeles"  # the demo set's pinned 'now' is in this zone
_SEGMENT = re.compile(r"([^.\[\]]+)|\[([^\]]+)\]")


class PathError(LookupError):
    """A check's path doesn't exist in the tool result."""


def resolve(data: Any, path: str) -> Any:
    """Follow ``path`` (see module docstring) into a tool result."""
    current = data
    for key, selector in _SEGMENT.findall(path):
        if key:
            if not isinstance(current, dict) or key not in current:
                raise PathError(f"no key {key!r}")
            current = current[key]
        elif "=" in selector:
            field, wanted = selector.split("=", 1)
            if not isinstance(current, list):
                raise PathError(f"[{selector}] needs a list")
            hits = [x for x in current if isinstance(x, dict) and str(x.get(field)) == wanted]
            if len(hits) != 1:
                raise PathError(f"[{selector}] matched {len(hits)} items")
            current = hits[0]
        else:
            if not isinstance(current, list):
                raise PathError(f"[{selector}] needs a list")
            try:
                current = current[int(selector)]
            except (ValueError, IndexError):
                raise PathError(f"no item [{selector}]") from None
    return current


def matches(actual: Any, expected: Any, tolerance: float = DEFAULT_TOLERANCE) -> bool:
    """Numbers within ``tolerance``; everything else exactly equal."""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    numeric = (int, float)
    if (
        isinstance(expected, numeric)
        and not isinstance(expected, bool)
        and isinstance(actual, numeric)
        and not isinstance(actual, bool)
    ):
        return abs(actual - expected) <= tolerance + 1e-9
    return bool(actual == expected)


@dataclass
class CheckResult:
    """One check's outcome: ``pass``, ``fail`` or ``todo`` (no expected value yet)."""

    question_id: str
    path: str
    status: str
    actual: Any = None
    expected: Any = None
    detail: str = ""


def _call(server: Any, tool: str, args: dict[str, Any]) -> Any:
    """Call ``tool``; an arg given as ``{from: {tool, args, path}}`` is looked up first."""
    resolved = {}
    for key, value in args.items():
        if isinstance(value, dict) and set(value) == {"from"}:
            src = value["from"]
            value = resolve(_call(server, src["tool"], src.get("args") or {}), src["path"])
        resolved[key] = value
    return asyncio.run(server.call_tool(tool, resolved)).structured_content


def run_questions(env: ToolEnv, questions: list[dict[str, Any]]) -> list[CheckResult]:
    """Call each question's tool through the MCP server and evaluate its checks.

    A question's ``before`` steps (e.g. an edit the owner asked for) run first,
    so questions with them go last in the file: their changes stay.
    """
    server = build_server(env)
    results: list[CheckResult] = []
    for q in questions:
        qid = str(q["id"])
        try:
            for step in q.get("before") or []:
                _call(server, step["tool"], step.get("args") or {})
            data = _call(server, q["tool"], q.get("args") or {})
        except ToolError as exc:
            results.append(CheckResult(qid, "(tool call)", "fail", detail=f"tool error: {exc}"))
            continue
        for check in q.get("checks", []):
            path, expected = check["path"], check.get("expect")
            try:
                actual = resolve(data, path)
            except PathError as exc:
                results.append(CheckResult(qid, path, "fail", expected=expected, detail=str(exc)))
                continue
            if expected is None:
                results.append(CheckResult(qid, path, "todo", actual=actual))
                continue
            tol = float(check.get("tolerance", DEFAULT_TOLERANCE))
            status = "pass" if matches(actual, expected, tol) else "fail"
            results.append(CheckResult(qid, path, status, actual, expected))
    return results


def load_questions(path: Path) -> tuple[dt.datetime | None, list[dict[str, Any]]]:
    """Read a question file. Returns (pinned 'now' or None, questions)."""
    doc = yaml.safe_load(path.read_text()) or {}
    now = doc.get("now")
    pinned = dt.datetime.fromisoformat(str(now)) if now else None
    if pinned is not None and pinned.tzinfo is None:
        raise ValueError(f"{path.name}: 'now' needs a UTC offset")
    return pinned, list(doc.get("questions") or [])


def report(results: list[CheckResult]) -> int:
    """Print results; return the process exit code (1 if anything failed)."""
    marks = {"pass": "PASS", "fail": "FAIL", "todo": "TODO"}
    for r in results:
        line = f"{marks[r.status]}  {r.question_id}  {r.path}"
        if r.status == "fail":
            line += f"  expected {r.expected!r}, got {r.actual!r}" if not r.detail else ""
            line += f"  {r.detail}" if r.detail else ""
        elif r.status == "todo":
            line += f"  (tool says {r.actual!r}; fill in expect from your statement)"
        print(line)
    counts = {s: sum(r.status == s for r in results) for s in marks}
    print(f"\n{counts['pass']} passed, {counts['fail']} failed, {counts['todo']} need a value")
    return 1 if counts["fail"] else 0


def _env(url: str, now: dt.datetime | None, categories: bool, *, writes: bool = False) -> ToolEnv:
    engine = make_engine(url, read_only=True)
    clock = (lambda: now) if now is not None else (lambda: now_local(get_settings()))
    return ToolEnv(
        session_factory=make_session_factory(engine),
        now=clock,
        categories=categories,
        # Only the throwaway fixture database lets questions make edits.
        profile_writer=make_session_factory(make_profile_engine(url)) if writes else None,
    )


def run_fixture(questions_path: Path = FIXTURE_QUESTIONS) -> list[CheckResult]:
    """Build the fake ledger in a temp folder and run the checked-in questions."""
    now, questions = load_questions(questions_path)
    with tempfile.TemporaryDirectory() as tmp:
        url = build_fixture_db(Path(tmp) / "evals.db")
        return run_questions(_env(url, now, categories=False, writes=True), questions)


def run_demo(questions_path: Path = DEMO_QUESTIONS) -> list[CheckResult]:
    """Build the demo database for the file's pinned day in a temp folder and run its questions."""
    from demo.seed import build_demo_db

    now, questions = load_questions(questions_path)
    if now is None:
        raise SystemExit(f"{questions_path.name} needs a pinned 'now' (the demo ends that day)")
    with tempfile.TemporaryDirectory() as tmp:
        url = build_demo_db(Path(tmp) / "demo.db", now.date(), ZoneInfo(DEMO_ZONE))
        return run_questions(_env(url, now, categories=False, writes=True), questions)


def run_real(questions_path: Path = REAL_QUESTIONS) -> list[CheckResult]:
    """Run the owner's questions against ``DATABASE_URL`` (read-only)."""
    if not questions_path.is_file():
        raise SystemExit(f"no {questions_path.name}; it's the owner's own (git-ignored) file")
    settings = get_settings()
    url = settings.database_url
    if not is_at_head(url) or not check_views(url):
        raise SystemExit("database schema or views are out of date; run `sync.cli db upgrade`")
    now, questions = load_questions(questions_path)
    return run_questions(_env(url, now, settings.enable_categories), questions)


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run one question set."""
    parser = argparse.ArgumentParser(prog="evals.run_evals", description="Golden evals")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--real", action="store_true", help="owner's set against DATABASE_URL")
    which.add_argument("--demo", action="store_true", help="demo set on freshly built demo data")
    parser.add_argument("--file", type=Path, help="question file (overrides the default)")
    args = parser.parse_args(argv)
    if args.real:
        results = run_real(args.file or REAL_QUESTIONS)
    elif args.demo:
        results = run_demo(args.file or DEMO_QUESTIONS)
    else:
        results = run_fixture(args.file or FIXTURE_QUESTIONS)
    return report(results)


if __name__ == "__main__":
    sys.exit(main())
