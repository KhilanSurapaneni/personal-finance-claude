"""Secret store backends and moving between them (CLAUDE.md §7.1, Phase 6a chunk 43).

The sops tests use a stand-in ``sops`` on PATH that "encrypts" by base64 and
records its arguments, so they run without sops or age installed.
"""

from __future__ import annotations

import json
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from common.config import PlaidEnv, Settings, get_settings
from common.redact import REDACTED, redact
from db import session as db_session
from sync import secrets
from sync.cli import app
from sync.secret_file import SecretFile, SecretFileError
from tests import factories as f
from tests.conftest import MemoryKeyring

CID = "5f3c2a1b0e9d8c7b6a5f4e3d"  # pragma: allowlist secret
SECRET = "0123456789abcdef0123456789abcd"  # pragma: allowlist secret  # gitleaks:allow
TOKEN = "access-sandbox-de3ce8ef-33f8-452c-a685-8671031fc0f6"
TOKEN2 = "access-sandbox-11111111-2222-3333-4444-555555555555"
VALUES = (CID, SECRET, TOKEN, TOKEN2)
runner = CliRunner()

FAKE_SOPS = """#!{python}
import base64, json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_SOPS_LOG"], "a") as log:
    log.write(" ".join(a for a in args if not a.startswith("/")) + "\\n")
if os.environ.get("FAKE_SOPS_FAIL"):
    sys.stderr.write("could not decrypt: " + os.environ["FAKE_SOPS_FAIL"] + "\\n")
    sys.exit(128)
if "--decrypt" in args:
    data = json.load(open(args[-1]))
    sys.stdout.write(base64.b64decode(data["data"]).decode())
else:
    plain = sys.stdin.read()
    sys.stdout.write(json.dumps({{"data": base64.b64encode(plain.encode()).decode(),
                                 "sops": {{"age": "fake"}}}}))
"""


def use_file_backend(monkeypatch: pytest.MonkeyPatch, path: Path, age: str = "") -> None:
    monkeypatch.setenv("SECRETS_BACKEND", "file")
    monkeypatch.setenv("SECRETS_FILE", str(path))
    if age:
        monkeypatch.setenv("SECRETS_AGE_RECIPIENTS", age)
    get_settings.cache_clear()


@pytest.fixture
def fake_sops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "sops"
    script.write_text(FAKE_SOPS.format(python=sys.executable))
    script.chmod(0o755)
    log = tmp_path / "sops.log"
    monkeypatch.setenv("PATH", f"{bin_dir}:{Path(sys.executable).parent}")
    monkeypatch.setenv("FAKE_SOPS_LOG", str(log))
    return log


@pytest.fixture
def db_with_items(
    session: Session, migrated_url: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[int]]:
    ids = [f.account(session).item_id, f.account(session).item_id]
    session.commit()
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    get_settings.cache_clear()
    db_session.get_engine.cache_clear()
    yield ids
    db_session.get_engine.cache_clear()


def assert_no_values(text: str) -> None:
    assert not any(v in text for v in VALUES)


# --- settings ---------------------------------------------------------------------


def test_file_backend_needs_a_path() -> None:
    with pytest.raises(ValueError, match="SECRETS_FILE"):
        Settings(secrets_backend="file")  # type: ignore[arg-type]


def test_keyring_is_the_default(memory_keyring: MemoryKeyring) -> None:
    secrets.set_access_token(1, TOKEN, PlaidEnv.SANDBOX)
    assert memory_keyring.store
    assert secrets.store_label() == "the Keychain"


# --- plain file -------------------------------------------------------------------


def test_plain_file_round_trip_is_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memory_keyring: MemoryKeyring
) -> None:
    path = tmp_path / "secrets.json"
    use_file_backend(monkeypatch, path)
    secrets.set_plaid_credentials(CID, SECRET, PlaidEnv.PRODUCTION)
    secrets.set_access_token(3, TOKEN, PlaidEnv.PRODUCTION)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert secrets.get_plaid_credentials(PlaidEnv.PRODUCTION).secret.get_secret_value() == SECRET
    assert secrets.get_access_token(3, PlaidEnv.PRODUCTION).get_secret_value() == TOKEN
    assert secrets.delete_access_token(3, PlaidEnv.PRODUCTION) is True
    assert secrets.delete_access_token(3, PlaidEnv.PRODUCTION) is False
    assert not memory_keyring.store  # nothing went to the Keychain
    assert json.loads(path.read_text()) == {
        "personal-finance.plaid.production": {"client_id": CID, "secret": SECRET}
    }
    assert secrets.store_label() == f"the secrets file ({path})"


def test_plain_file_readable_by_others_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "secrets.json"
    path.write_text(json.dumps({"personal-finance.plaid.sandbox": {"secret": SECRET}}))
    path.chmod(0o644)
    with pytest.raises(SecretFileError, match="chmod 600") as exc:
        SecretFile(path).read()
    assert_no_values(str(exc.value))


def test_broken_file_errors_never_show_content(tmp_path: Path) -> None:
    path = tmp_path / "secrets.json"
    path.write_text(f'{{"personal-finance.plaid.sandbox": {{"secret": "{SECRET}"')
    path.chmod(0o600)
    with pytest.raises(SecretFileError, match="not valid JSON") as exc:
        SecretFile(path).read()
    assert_no_values(str(exc.value))
    path.write_text(json.dumps({"personal-finance.plaid.sandbox": {"secret": 5}}))
    with pytest.raises(SecretFileError, match="must map names to strings"):
        SecretFile(path).read()


def test_values_read_from_a_file_are_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "secrets.json"
    SecretFile(path).write({"personal-finance.plaid.sandbox.access-tokens": {"item:9": TOKEN2}})
    use_file_backend(monkeypatch, path)
    secrets.get_access_token(9, PlaidEnv.SANDBOX)
    assert redact(f"oops {TOKEN2}") == f"oops {REDACTED}"


# --- sops-encrypted file ----------------------------------------------------------


def test_encrypted_file_never_holds_plaintext(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_sops: Path
) -> None:
    path = tmp_path / "secrets.enc.json"
    use_file_backend(monkeypatch, path, age="age1examplerecipient")
    secrets.set_access_token(4, TOKEN, PlaidEnv.PRODUCTION)
    assert "sops" in json.loads(path.read_text())
    assert_no_values(path.read_text())
    assert secrets.get_access_token(4, PlaidEnv.PRODUCTION).get_secret_value() == TOKEN
    assert "--age age1examplerecipient" in fake_sops.read_text()


def test_encrypted_file_stays_encrypted_without_recipients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_sops: Path
) -> None:
    path = tmp_path / "secrets.enc.json"
    SecretFile(path, "age1examplerecipient").write({})
    use_file_backend(monkeypatch, path)  # no SECRETS_AGE_RECIPIENTS: .sops.yaml rules
    secrets.set_access_token(5, TOKEN, PlaidEnv.PRODUCTION)
    assert_no_values(path.read_text())
    assert "--filename-override" in fake_sops.read_text().splitlines()[-1]


def test_sops_failure_hides_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_sops: Path
) -> None:
    path = tmp_path / "secrets.enc.json"
    SecretFile(path, "age1examplerecipient").write({"personal-finance.plaid.sandbox": {}})
    monkeypatch.setenv("FAKE_SOPS_FAIL", SECRET)  # pretend sops echoed something private
    with pytest.raises(SecretFileError, match="couldn't decrypt") as exc:
        SecretFile(path).read()
    assert SECRET not in str(exc.value)


def test_missing_sops_is_a_clear_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(SecretFileError, match="sops is not installed"):
        SecretFile(tmp_path / "s.json", "age1examplerecipient").write({})


# --- moving between stores --------------------------------------------------------


def test_export_then_import_round_trip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    memory_keyring: MemoryKeyring,
    db_with_items: list[int],
) -> None:
    a, b = db_with_items
    secrets.set_plaid_credentials(CID, SECRET, PlaidEnv.SANDBOX)
    secrets.set_access_token(a, TOKEN, PlaidEnv.SANDBOX)
    secrets.set_access_token(b, TOKEN2, PlaidEnv.SANDBOX)
    secrets.set_access_token(999, TOKEN2, PlaidEnv.SANDBOX)  # not in this DB: not exported
    out = tmp_path / "export.json"

    result = runner.invoke(app, ["secrets", "export", "--to", str(out)])
    assert result.exit_code == 0, result.output
    assert "2 credential value(s) and 2 access token(s)" in result.output
    assert_no_values(result.output)
    assert stat.S_IMODE(out.stat().st_mode) == 0o600

    # Into a file backend on the "new host".
    store = tmp_path / "store.json"
    use_file_backend(monkeypatch, store)
    result = runner.invoke(app, ["secrets", "import", "--from", str(out)])
    assert result.exit_code == 0, result.output
    assert "Imported 2 credential value(s) and 2 access token(s)" in result.output
    assert_no_values(result.output)
    assert secrets.get_access_token(b, PlaidEnv.SANDBOX).get_secret_value() == TOKEN2
    assert secrets.has_plaid_credentials(PlaidEnv.SANDBOX)

    # Importing again keeps what is there unless --replace.
    again = runner.invoke(app, ["secrets", "import", "--from", str(out)])
    assert "Imported 0" in again.output and "Kept 4 value(s)" in again.output


def test_export_encrypted_with_age(
    tmp_path: Path, fake_sops: Path, memory_keyring: MemoryKeyring, db_with_items: list[int]
) -> None:
    secrets.set_access_token(db_with_items[0], TOKEN, PlaidEnv.SANDBOX)
    out = tmp_path / "export.enc.json"
    result = runner.invoke(
        app, ["secrets", "export", "--to", str(out), "--age", "age1examplerecipient"]
    )
    assert result.exit_code == 0, result.output
    assert "encrypted with sops" in result.output
    assert_no_values(out.read_text())


def test_export_refuses_to_overwrite_or_write_nothing(
    tmp_path: Path, memory_keyring: MemoryKeyring, db_with_items: list[int]
) -> None:
    out = tmp_path / "export.json"
    empty = runner.invoke(app, ["secrets", "export", "--to", str(out)])
    assert empty.exit_code == 1 and "Nothing to export" in empty.output
    assert not out.exists()
    out.write_text("{}")
    secrets.set_access_token(db_with_items[0], TOKEN, PlaidEnv.SANDBOX)
    result = runner.invoke(app, ["secrets", "export", "--to", str(out)])
    assert result.exit_code == 1 and "--force" in result.output
    assert out.read_text() == "{}"


def test_import_rejects_unknown_names(tmp_path: Path, memory_keyring: MemoryKeyring) -> None:
    src = tmp_path / "in.json"
    SecretFile(src).write({"someone-else.service": {"password": SECRET}})
    result = runner.invoke(app, ["secrets", "import", "--from", str(src)])
    assert result.exit_code == 1 and "unexpected secret name" in result.output
    assert_no_values(result.output)
    assert not memory_keyring.store


def test_import_into_its_own_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "store.json"
    SecretFile(store).write({})
    use_file_backend(monkeypatch, store)
    result = runner.invoke(app, ["secrets", "import", "--from", str(store)])
    assert result.exit_code == 1 and "already the secret store" in result.output


def test_import_into_the_keychain(tmp_path: Path, memory_keyring: MemoryKeyring) -> None:
    src = tmp_path / "in.json"
    SecretFile(src).write(
        {
            "personal-finance.plaid.production": {"client_id": CID, "secret": SECRET},
            "personal-finance.plaid.production.access-tokens": {"item:2": TOKEN},
        }
    )
    written = secrets.import_entries(SecretFile(src).read())
    assert (written.credentials, written.access_tokens) == (2, 1)
    assert secrets.get_access_token(2, PlaidEnv.PRODUCTION).get_secret_value() == TOKEN
    assert secrets.get_plaid_credentials(PlaidEnv.PRODUCTION).client_id.get_secret_value() == CID


def test_status_names_the_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    use_file_backend(monkeypatch, tmp_path / "store.json")
    result = runner.invoke(app, ["secrets", "status"])
    assert result.exit_code == 0
    assert "secret store: the secrets file" in result.output


def test_touching_a_secret_never_caches_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fixtures store tokens before pointing DATABASE_URL at a test DB."""
    secrets.set_access_token(1, TOKEN, PlaidEnv.SANDBOX)
    secrets.store_label()
    monkeypatch.setenv("DATABASE_URL", "sqlite:///elsewhere.db")
    assert get_settings().database_url == "sqlite:///elsewhere.db"
