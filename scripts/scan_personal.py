"""Find the owner's personal strings in the repo before it's published (Phase 6a, chunk 39).

The denylist lives **outside the repo** (default
``~/.config/personal-finance/denylist.txt``, or ``PERSONAL_DENYLIST``): one
entry per line (names, employer, landlord, hostnames, emails...), ``#`` starts
a comment. Matching ignores case. Entries shorter than 3 characters are
skipped (they'd match everywhere).

Output names only *where* a match is and *which entry number* matched, never
the matched text, so it's safe in CI logs:

    tests/unit/test_x.py:42  entry 7
    history a1b2c3d tests/old.py:10  entry 7
    history a1b2c3d (commit message)  entry 3

Usage:
    uv run python -m scripts.scan_personal              # tracked + untracked, not ignored
    uv run python -m scripts.scan_personal --history    # also every commit and message
    uv run python -m scripts.scan_personal --summary    # counts per entry only

Exit code 1 when anything matches, 2 when the denylist is missing.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DENYLIST = Path("~/.config/personal-finance/denylist.txt")
MIN_ENTRY = 3
SKIP_FILES = frozenset({"uv.lock", "web/pnpm-lock.yaml"})
# Lines where the owner's identity is meant to be public: LICENSE's copyright
# line, and the README's clone command (the GitHub username is in the URL).
PUBLIC_LINES: dict[str, re.Pattern[str]] = {
    "LICENSE": re.compile(r"^Copyright \(c\) \d{4}"),
    "README.md": re.compile(r"^git clone https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+\.git$"),
}
NOREPLY = re.compile(r"@users\.noreply\.github\.com$", re.IGNORECASE)


@dataclass(frozen=True)
class Hit:
    where: str  # "path:line" or "history <sha> path:line" / "history <sha> (commit message)"
    entry: int  # 1-based line number in the denylist


def denylist_path() -> Path:
    return Path(os.environ.get("PERSONAL_DENYLIST", str(DEFAULT_DENYLIST))).expanduser()


def load_denylist(path: Path) -> dict[int, str]:
    """Entries by their line number in the file (comments and short lines skipped)."""
    entries: dict[int, str] = {}
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        text = raw.split("#", 1)[0].strip()
        if len(text) >= MIN_ENTRY:
            entries[n] = text
    return entries


def compile_entries(entries: dict[int, str]) -> list[tuple[int, re.Pattern[str]]]:
    """Case-insensitive, whitespace-tolerant patterns ("Jane  Doe" matches "jane doe")."""
    out = []
    for n, text in entries.items():
        words = [re.escape(w) for w in text.split()]
        out.append((n, re.compile(r"\s+".join(words), re.IGNORECASE)))
    return out


def scan_text(
    text: str,
    patterns: list[tuple[int, re.Pattern[str]]],
    prefix: str,
    path: str | None = None,
) -> Iterator[Hit]:
    public = PUBLIC_LINES.get(path) if path else None
    for lineno, line in enumerate(text.splitlines(), start=1):
        if public is not None and public.match(line):
            continue
        for n, pat in patterns:
            if pat.search(line):
                yield Hit(f"{prefix}:{lineno}", n)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, errors="replace"
    ).stdout


def tree_files(repo: Path) -> list[str]:
    """Tracked files plus untracked ones that aren't ignored (what a commit could add)."""
    names = _git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    return sorted({n for n in names.split("\0") if n and n not in SKIP_FILES})


def _is_text(data: bytes) -> bool:
    return b"\0" not in data[:8192]


def scan_tree(repo: Path, patterns: list[tuple[int, re.Pattern[str]]]) -> Iterator[Hit]:
    for name in tree_files(repo):
        path = repo / name
        if not path.is_file():
            continue
        data = path.read_bytes()
        if not _is_text(data):
            continue
        yield from scan_text(data.decode("utf-8", "replace"), patterns, name, name)
        # The path itself can be personal too (e.g. a fixture named after someone).
        for n, pat in patterns:
            if pat.search(name):
                yield Hit(f"{name} (file name)", n)


def scan_history(repo: Path, patterns: list[tuple[int, re.Pattern[str]]]) -> Iterator[Hit]:
    """Every blob reachable from any ref, reported once per (commit, path), plus messages."""
    seen_blobs: set[str] = set()
    for sha in _git(repo, "rev-list", "--all").split():
        short = sha[:9]
        # The author's name is public by design (as in LICENSE); their email only
        # when it is GitHub's noreply address. The message is always checked.
        email = _git(repo, "log", "-1", "--format=%ae%n%ce", sha).split()
        message = _git(repo, "log", "-1", "--format=%B", sha)
        checked = [message, *(e for e in email if not NOREPLY.search(e))]
        for n, pat in patterns:
            if any(pat.search(text) for text in checked):
                yield Hit(f"history {short} (commit message or author email)", n)
        for row in _git(repo, "ls-tree", "-r", "-z", sha).split("\0"):
            if not row:
                continue
            meta, path = row.split("\t", 1)
            _mode, kind, blob = meta.split()
            if kind != "blob" or path in SKIP_FILES or blob in seen_blobs:
                continue
            seen_blobs.add(blob)
            data = subprocess.run(
                ["git", "cat-file", "blob", blob], cwd=repo, check=True, capture_output=True
            ).stdout
            if _is_text(data):
                yield from scan_text(
                    data.decode("utf-8", "replace"), patterns, f"history {short} {path}", path
                )


def report(hits: Iterable[Hit], summary: bool) -> int:
    found = list(hits)
    if summary:
        counts = Counter(h.entry for h in found)
        for entry, count in sorted(counts.items()):
            print(f"entry {entry}: {count} match(es)")
    else:
        for h in found:
            print(f"{h.where}  entry {h.entry}")
    print(f"{len(found)} match(es)" if found else "No personal strings found.", file=sys.stderr)
    return 1 if found else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scan_personal", description=__doc__.split("\n\n")[0])
    parser.add_argument("--history", action="store_true", help="also scan every commit")
    parser.add_argument("--summary", action="store_true", help="counts per entry only")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)

    path = denylist_path()
    if not path.is_file():
        print(
            f"No denylist at {path}. Create it (one personal string per line) or set "
            "PERSONAL_DENYLIST.",
            file=sys.stderr,
        )
        return 2
    patterns = compile_entries(load_denylist(path))
    hits: Iterable[Hit] = scan_tree(args.repo, patterns)
    if args.history:
        hits = [*hits, *scan_history(args.repo, patterns)]
    return report(hits, args.summary)


if __name__ == "__main__":
    raise SystemExit(main())
