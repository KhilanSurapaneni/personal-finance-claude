"""A secrets file: the secret store for Linux, Docker and servers (CLAUDE.md §7.1).

Same names as the Keychain entries, kept as JSON::

    {"personal-finance.plaid.production": {"client_id": "...", "secret": "..."},
     "personal-finance.plaid.production.access-tokens": {"item:3": "..."}}

Two forms, picked by the file's content:

- **sops-encrypted** (recommended): the file has a top-level ``"sops"`` key.
  It is read with ``sops --decrypt`` and written back with ``sops --encrypt``
  for the age recipients in ``SECRETS_AGE_RECIPIENTS`` (or the repo's
  ``.sops.yaml`` rules). The plaintext only ever exists in memory.
- **plain JSON** with owner-only permissions (``chmod 600``), e.g. a file
  mounted into a container from an encrypted volume. Refused if anyone but the
  owner can read it.

Nothing here prints, logs or raises with a secret value in it. Only ``sync``
may import this module (``tests/unit/test_boundaries.py``).
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path

Entries = dict[str, dict[str, str]]

SOPS_TIMEOUT_S = 60


class SecretFileError(RuntimeError):
    """The secrets file can't be read or written (the message never has values)."""


class SecretFile:
    """Read and write one secrets file. Every write rewrites the whole file."""

    def __init__(self, path: str | Path, age_recipients: str = "") -> None:
        self.path = Path(path).expanduser()
        self.age_recipients = age_recipients.strip()

    # --- the store interface (same shape as keyring) ------------------------------

    def get_password(self, service: str, user: str) -> str | None:
        return self.read().get(service, {}).get(user)

    def set_password(self, service: str, user: str, value: str) -> None:
        entries = self.read()
        entries.setdefault(service, {})[user] = value
        self.write(entries)

    def delete_password(self, service: str, user: str) -> bool:
        entries = self.read()
        if user not in entries.get(service, {}):
            return False
        del entries[service][user]
        if not entries[service]:
            del entries[service]
        self.write(entries)
        return True

    # --- whole file ---------------------------------------------------------------

    def exists(self) -> bool:
        return self.path.exists()

    def is_encrypted(self) -> bool:
        """True if the file on disk is sops-encrypted."""
        return self.exists() and "sops" in self._load_raw()

    def read(self) -> Entries:
        """Every entry, decrypted. An absent file is empty."""
        if not self.exists():
            return {}
        raw = self._load_raw()
        if "sops" in raw:
            raw = _parse(self._sops("--decrypt", "--output-type", "json", str(self.path)))
        else:
            self._check_private()
        return _validate(raw)

    def write(self, entries: Mapping[str, Mapping[str, str]]) -> None:
        """Replace the file's contents (encrypted if it already is, or recipients are set)."""
        data = json.dumps(_validate({k: dict(v) for k, v in entries.items()}), indent=2) + "\n"
        encrypt = bool(self.age_recipients) or self.is_encrypted()
        if encrypt:
            args = ["--encrypt", "--input-type", "json", "--output-type", "json"]
            if self.age_recipients:
                args += ["--age", self.age_recipients]
            else:  # an encrypted file without recipients set: use .sops.yaml rules
                args += ["--filename-override", str(self.path)]
            data = self._sops(*args, "/dev/stdin", stdin=data)
        self._atomic_write(data)

    # --- helpers ------------------------------------------------------------------

    def _load_raw(self) -> dict[str, object]:
        try:
            text = self.path.read_text()
        except OSError as exc:
            raise SecretFileError(f"can't read {self.path}: {exc.strerror}") from None
        return _parse(text)

    def _check_private(self) -> None:
        mode = self.path.stat().st_mode
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise SecretFileError(
                f"{self.path} is readable by other users; run: chmod 600 {self.path}"
            )

    def _sops(self, *args: str, stdin: str | None = None) -> str:
        sops = shutil.which("sops")
        if sops is None:
            raise SecretFileError("sops is not installed (needed for an encrypted secrets file)")
        try:
            done = subprocess.run(  # noqa: S603 (fixed argv, no shell)
                [sops, *args],
                input=stdin,
                capture_output=True,
                text=True,
                timeout=SOPS_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise SecretFileError("sops timed out") from None
        if done.returncode != 0:
            # sops's stderr names the problem (no key, wrong recipient) but is not
            # echoed: keep error text free of anything read from the file.
            action = "decrypt" if "--decrypt" in args else "encrypt"
            raise SecretFileError(
                f"sops couldn't {action} {self.path} (exit {done.returncode}); "
                "check your age key (SOPS_AGE_KEY_FILE) and recipients"
            )
        return done.stdout

    def _atomic_write(self, data: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=f".{self.path.name}.")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def _parse(text: str) -> dict[str, object]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        # The message has a position only, never the content.
        raise SecretFileError(f"secrets file is not valid JSON (line {exc.lineno})") from None
    if not isinstance(data, dict):
        raise SecretFileError("secrets file must hold a JSON object")
    return data


def _validate(raw: Mapping[str, object]) -> Entries:
    entries: Entries = {}
    for service, users in raw.items():
        if not isinstance(users, dict) or not all(
            isinstance(u, str) and isinstance(v, str) for u, v in users.items()
        ):
            raise SecretFileError(f"secrets file: {service!r} must map names to strings")
        entries[service] = dict(users)
    return entries
