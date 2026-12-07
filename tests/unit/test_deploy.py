"""The Docker path's security rules, checked statically (CLAUDE.md §7.2, §12, §13.2).

CI also builds the image for amd64 + arm64 and smoke-tests it; these tests keep
the files honest on any machine, with or without Docker.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
COMPOSE: dict[str, Any] = yaml.safe_load((DEPLOY / "docker-compose.yml").read_text())
SERVICES: dict[str, dict[str, Any]] = COMPOSE["services"]
APP_SERVICES = ("sync", "mcp", "api")
DOCKERFILE = (DEPLOY / "Dockerfile").read_text()
FIRST_PARTY = ("common", "db", "sync", "mcp_server", "api", "evals", "scripts", "demo", "tests")


def _mounts(service: dict[str, Any]) -> list[str]:
    out = []
    for v in service.get("volumes", []):
        out.append(v if isinstance(v, str) else f"{v['source']}:{v['target']}")
    return out


# --- network ----------------------------------------------------------------------


def test_nothing_publishes_a_port() -> None:
    for name, service in SERVICES.items():
        assert "ports" not in service, f"{name} publishes a port"
        assert service.get("network_mode") != "host", f"{name} uses host networking"


def test_tunnel_and_dashboard_share_their_servers_namespace() -> None:
    assert SERVICES["cloudflared"]["network_mode"] == "service:mcp"
    assert SERVICES["api"]["network_mode"] == "service:tailscale"
    assert SERVICES["api"]["profiles"] == SERVICES["tailscale"]["profiles"] == ["dashboard"]


def test_servers_keep_their_localhost_only_commands() -> None:
    assert SERVICES["mcp"]["command"] == ["python", "-m", "mcp_server", "--http", "--port", "8765"]
    assert SERVICES["api"]["command"] == ["python", "-m", "api", "--port", "8766"]
    assert SERVICES["sync"]["command"] == ["python", "-m", "sync.cli", "daemon"]


def test_tailscale_serves_the_dashboard_on_the_tailnet_only() -> None:
    serve = json.loads((DEPLOY / "tailscale" / "serve.json").read_text())
    (site,) = serve["Web"].values()
    assert site["Handlers"] == {"/": {"Proxy": "http://127.0.0.1:8766"}}
    assert set(serve["AllowFunnel"].values()) == {False}  # never Funnel
    assert SERVICES["tailscale"]["environment"]["TS_USERSPACE"] == "true"


def test_tunnel_example_forwards_only_mcp() -> None:
    config = yaml.safe_load((DEPLOY / "cloudflared" / "config.docker.example.yml").read_text())
    first, last = config["ingress"]
    assert first["path"] == "^/mcp/?$" and first["service"] == "http://127.0.0.1:8765"
    assert last == {"service": "http_status:404"}
    assert config["credentials-file"].startswith("/etc/cloudflared/")


# --- containers -------------------------------------------------------------------


@pytest.mark.parametrize("name", [*APP_SERVICES, "cloudflared"])
def test_containers_are_locked_down(name: str) -> None:
    service = SERVICES[name]
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert service["restart"] == "unless-stopped"


@pytest.mark.parametrize("name", APP_SERVICES)
def test_app_containers_run_as_the_data_owner_not_root(name: str) -> None:
    user = SERVICES[name]["user"]
    assert user.startswith("${FINANCE_UID:-10001}:")
    assert "root" not in user and not user.startswith("0")


def test_only_sync_gets_the_secrets_file_and_age_key() -> None:
    sync_env = SERVICES["sync"]["environment"]
    assert sync_env["SECRETS_BACKEND"] == "file"  # pragma: allowlist secret
    assert sync_env["SECRETS_FILE"].startswith("/data/")
    assert any(m.endswith(":/run/age/keys.txt") for m in _mounts(SERVICES["sync"]))
    key = next(v for v in SERVICES["sync"]["volumes"] if isinstance(v, dict))
    assert key["read_only"] is True and key["bind"]["create_host_path"] is False
    for name in ("mcp", "api"):
        env = SERVICES[name]["environment"]
        assert env["SECRETS_BACKEND"] == "keyring"  # pragma: allowlist secret
        assert env["SECRETS_FILE"] == ""
        assert not any("age" in m for m in _mounts(SERVICES[name]))


def test_one_data_folder_for_everything() -> None:
    for name in APP_SERVICES:
        assert "${FINANCE_DATA:-../data}:/data" in _mounts(SERVICES[name])
        assert SERVICES[name]["environment"]["DATABASE_URL"].startswith("sqlite:////data/")


@pytest.mark.parametrize("name", APP_SERVICES)
def test_app_containers_have_health_checks(name: str) -> None:
    assert SERVICES[name]["healthcheck"]["test"][0] == "CMD"


# --- image ------------------------------------------------------------------------


def test_image_runs_as_a_non_root_user() -> None:
    users = re.findall(r"^USER\s+(\S+)", DOCKERFILE, re.MULTILINE)
    assert users == ["finance"]


def test_base_images_are_pinned() -> None:
    images = re.findall(r"^FROM\s+(\S+)", DOCKERFILE, re.MULTILINE)
    images += re.findall(r"COPY --from=(\S+:\S+)", DOCKERFILE)
    images += [s["image"] for s in SERVICES.values() if "image" in s and "${" not in s["image"]]
    for image in images:
        tag = image.rsplit(":", 1)[-1] if ":" in image else ""
        assert tag and tag not in ("latest", "stable", "unstable"), image


def test_sops_download_is_checksum_verified_for_both_architectures() -> None:
    for arch in ("amd64", "arm64"):
        assert re.search(rf"SOPS_SHA256_{arch}=[0-9a-f]{{64}}\b", DOCKERFILE)
    assert "sha256sum -c" in DOCKERFILE


def test_dockerignore_is_an_allow_list_without_private_files() -> None:
    lines = [
        line.strip()
        for line in (ROOT / ".dockerignore").read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert lines[0] == "*"
    allowed = {line[1:].rstrip("/") for line in lines if line.startswith("!")}
    assert not allowed & {".env", "CLAUDE.local.md", "backups", "data", "finance.db", "tests"}
    assert {"**/*.db", "**/.env", "**/secrets*.json"} <= set(lines)


def test_image_copies_every_first_party_package_it_imports() -> None:
    copied = set(re.findall(r"^COPY (\w+)/ \1/", DOCKERFILE, re.MULTILINE))
    needed: set[str] = set()
    for package in copied:
        for path in (ROOT / package).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    top = node.module.split(".")[0]
                elif isinstance(node, ast.Import):
                    top = node.names[0].name.split(".")[0]
                else:
                    continue
                if top in FIRST_PARTY:
                    needed.add(top)
    assert needed <= copied, f"image is missing {sorted(needed - copied)}"
    assert "web/build" in DOCKERFILE


def test_ci_builds_both_architectures() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert "platforms: linux/amd64,linux/arm64" in ci


# --- linking from inside the container ----------------------------------------------


@pytest.mark.parametrize("command", [["link"], ["relink", "1"]])
def test_container_flag_is_refused_outside_the_image(
    command: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from sync import cli

    monkeypatch.delenv("FINANCE_IN_CONTAINER", raising=False)
    monkeypatch.setattr(cli, "_client", lambda env: pytest.fail("must refuse before Plaid"))
    result = CliRunner().invoke(cli.app, [*command, "--container", "--no-open"])
    assert result.exit_code == 2 and "only for the Docker image" in result.output


def test_container_flag_inside_the_image(monkeypatch: pytest.MonkeyPatch) -> None:
    from sync import cli

    assert cli._link_bind(False) == "127.0.0.1"
    monkeypatch.setenv("FINANCE_IN_CONTAINER", "1")
    assert cli._link_bind(True) == "0.0.0.0"  # noqa: S104
    assert "FINANCE_IN_CONTAINER=1" in DOCKERFILE
