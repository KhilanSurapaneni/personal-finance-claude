"""The personal-data scan (Phase 6a, chunk 39): finds entries, never prints them."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import scan_personal as scan

PRIVATE_NAME = "Jordan Example"


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=t@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    (root / "keep.py").write_text("x = 1\n")
    (root / "old.py").write_text(f"payee = '{PRIVATE_NAME}'\n")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first")
    (root / "old.py").unlink()  # gone from the tree, still in history
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "remove it")
    (root / "new.txt").write_text("hello\nfrom  JORDAN   example\n")  # untracked, not ignored
    (root / ".gitignore").write_text("ignored.txt\n")
    (root / "ignored.txt").write_text(PRIVATE_NAME)
    return root


@pytest.fixture
def denylist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "denylist.txt"
    path.write_text(f"# my private list\n{PRIVATE_NAME}\nab\nnobody-matches-this\n")
    monkeypatch.setenv("PERSONAL_DENYLIST", str(path))
    return path


def test_tree_scan_finds_untracked_but_not_ignored(
    repo: Path, denylist: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert scan.main(["--repo", str(repo)]) == 1
    out = capsys.readouterr()
    assert out.out.splitlines() == ["new.txt:2  entry 2"]
    assert PRIVATE_NAME.lower() not in (out.out + out.err).lower()


def test_history_scan_finds_deleted_files(
    repo: Path, denylist: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert scan.main(["--repo", str(repo), "--history"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith("history ") and "old.py:1  entry 2" in line for line in lines)


def test_summary_and_clean_and_missing(
    repo: Path, denylist: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert scan.main(["--repo", str(repo), "--summary"]) == 1
    assert capsys.readouterr().out == "entry 2: 1 match(es)\n"
    (repo / "new.txt").unlink()
    assert scan.main(["--repo", str(repo)]) == 0
    monkeypatch.setenv("PERSONAL_DENYLIST", str(repo / "nope.txt"))
    assert scan.main(["--repo", str(repo)]) == 2


def test_short_entries_and_comments_are_skipped(denylist: Path) -> None:
    assert scan.load_denylist(denylist) == {2: PRIVATE_NAME, 4: "nobody-matches-this"}


def test_license_copyright_line_is_public(repo: Path, denylist: Path) -> None:
    """The owner's name may appear on LICENSE's copyright line, and nowhere else."""
    (repo / "LICENSE").write_text(
        f"MIT License\n\nCopyright (c) 2026 {PRIVATE_NAME}\n\nThanks, {PRIVATE_NAME}\n"
    )
    (repo / "NOTICE").write_text(f"Copyright (c) 2026 {PRIVATE_NAME}\n")
    patterns = scan.compile_entries(scan.load_denylist(denylist))
    where = {hit.where for hit in scan.scan_tree(repo, patterns)}
    assert "LICENSE:3" not in where
    assert "LICENSE:5" in where  # other lines of LICENSE are still checked
    assert "NOTICE:1" in where  # only LICENSE gets the exception
    git(repo, "add", "LICENSE")
    git(repo, "commit", "-q", "-m", "license")
    history = {hit.where for hit in scan.scan_history(repo, patterns)}
    assert not any(w.endswith("LICENSE:3") for w in history)


def _commit_as(repo: Path, name: str, email: str, message: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            f"user.name={name}",
            "-c",
            f"user.email={email}",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            message,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def test_history_author_name_public_email_only_if_noreply(tmp_path: Path, denylist: Path) -> None:
    repo = tmp_path / "authors"
    repo.mkdir()
    git(repo, "init", "-q")
    handle = "jordanexample"
    denylist.write_text(f"{PRIVATE_NAME}\n{handle}\n")
    patterns = scan.compile_entries(scan.load_denylist(denylist))
    _commit_as(repo, PRIVATE_NAME, f"1+{handle}@users.noreply.github.com", "release")
    assert list(scan.scan_history(repo, patterns)) == []
    _commit_as(repo, PRIVATE_NAME, f"{handle}@mail.example", "second")
    _commit_as(repo, "Someone", "s@example.com", f"thanks {PRIVATE_NAME}")
    hits = list(scan.scan_history(repo, patterns))
    assert sorted(h.entry for h in hits) == [1, 2]  # the message, then the real email


def test_readme_clone_line_is_public(repo: Path, denylist: Path) -> None:
    (repo / "README.md").write_text(
        "git clone https://github.com/jordan-example/some-repo.git\nMade by Jordan Example\n"
    )
    denylist.write_text(f"{PRIVATE_NAME}\njordan-example\n")
    patterns = scan.compile_entries(scan.load_denylist(denylist))
    where = {h.where for h in scan.scan_tree(repo, patterns) if h.where.startswith("README")}
    assert where == {"README.md:2"}
