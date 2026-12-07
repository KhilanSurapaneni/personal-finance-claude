"""Repo basics for the open-source release (Phase 6a, chunk 49).

The version lives in pyproject.toml and web/package.json; CHANGELOG.md must
have an entry for it. The files a stranger looks for must exist.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _version() -> str:
    return str(tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"])


def test_version_is_semver() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", _version())


def test_web_version_matches() -> None:
    package = json.loads((REPO / "web" / "package.json").read_text())
    assert package["version"] == _version()


def test_changelog_has_the_version() -> None:
    changelog = (REPO / "CHANGELOG.md").read_text()
    assert "## [Unreleased]" in changelog
    assert f"## [{_version()}]" in changelog


def test_community_files_exist() -> None:
    for name in (
        "LICENSE",
        "README.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "CHANGELOG.md",
        ".github/ISSUE_TEMPLATE/bug_report.yml",
        ".github/ISSUE_TEMPLATE/feature_request.yml",
        ".github/ISSUE_TEMPLATE/config.yml",
        ".github/pull_request_template.md",
    ):
        assert (REPO / name).is_file(), name
    assert (REPO / "LICENSE").read_text().startswith("MIT License")


def test_issue_templates_parse() -> None:
    import yaml

    for path in (REPO / ".github" / "ISSUE_TEMPLATE").glob("*.yml"):
        data = yaml.safe_load(path.read_text())
        assert isinstance(data, dict), path.name
        if path.name != "config.yml":
            assert data["name"] and data["body"], path.name
