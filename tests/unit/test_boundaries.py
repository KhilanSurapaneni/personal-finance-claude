"""Architecture boundaries enforced by static import scanning (CLAUDE.md §3, §7.1).

Only the sync service may touch Plaid or secrets. The MCP server, the shared
db layer and common helpers must never import them, even indirectly via a
module-level import.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# Modules that hold or use Plaid secrets.
SECRET_MODULES = ("sync.secrets", "sync.secret_file", "sync.plaid_client", "plaid", "keyring")
# Packages that must stay free of them.
PROTECTED_PACKAGES = ("mcp_server", "db", "common", "api")
# sync submodules that are fine for others to import (none yet; keep explicit).


def imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def _violations(package: str) -> list[str]:
    out = []
    for path in (ROOT / package).rglob("*.py"):
        for mod in imported_modules(path):
            if any(mod == s or mod.startswith(s + ".") for s in SECRET_MODULES) or mod == "sync":
                out.append(f"{path.relative_to(ROOT)} imports {mod}")
    return out


@pytest.mark.parametrize("package", PROTECTED_PACKAGES)
def test_protected_packages_never_import_secrets(package: str) -> None:
    if not (ROOT / package).exists():
        pytest.skip(f"{package}/ not created yet")
    assert _violations(package) == []


def test_dashboard_api_is_separate_from_the_mcp_server() -> None:
    """The dashboard reads shared ``db`` queries; it never reuses Claude's server code."""
    bad = [
        f"{path.relative_to(ROOT)} imports {mod}"
        for path in (ROOT / "api").rglob("*.py")
        for mod in imported_modules(path)
        if mod == "mcp_server" or mod.startswith("mcp_server.")
    ]
    assert bad == []


def test_scanner_catches_violations(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text("from sync import secrets\nimport keyring\nfrom plaid.api import plaid_api\n")
    mods = imported_modules(bad)
    assert {"sync.secrets", "keyring", "plaid.api"} <= mods
