"""Scrub secrets from log output (CLAUDE.md §7.1, §15).

Two layers:
1. **Pattern redaction** for anything shaped like a Plaid token
   (``access-…``, ``public-…``, ``link-…``) or a bearer header.
2. **Exact redaction** for every secret value the process has loaded
   (Plaid client_id/secret, access tokens, MCP token). ``sync.secrets``
   registers values here as soon as it reads them.

``install_redaction()`` attaches a filter to the root logger's handlers, so
records from every module are scrubbed, including formatted tracebacks.
"""

from __future__ import annotations

import logging
import re
import threading

REDACTED = "[REDACTED]"

_TOKEN_PATTERNS = [
    # Plaid tokens: access-sandbox-<uuid>, public-production-<uuid>, link-sandbox-<uuid>, …
    re.compile(
        r"\b(?:access|public|link|processor)-(?:sandbox|development|production)-[0-9a-fA-F-]{8,}"
    ),
    # Authorization headers / bearer tokens.
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    # "secret": "…", client_id=…, access_token: … in JSON-ish or query-ish text.
    re.compile(
        r"""(?ix)
        (["']?(?:secret|client_id|access_token|public_token|mcp_token|api[_-]?key)["']?
        \s*[:=]\s*)
        (["']?)[^"'\s,}&]+\2
        """
    ),
]

_known: set[str] = set()
_lock = threading.Lock()
_MIN_SECRET_LEN = 8  # don't redact tiny strings that would mangle normal text


def register_secret(value: str | None) -> None:
    """Remember a secret value so it is redacted wherever it appears."""
    if value and len(value) >= _MIN_SECRET_LEN:
        with _lock:
            _known.add(value)


def forget_secrets() -> None:
    """Clear registered secrets (tests only)."""
    with _lock:
        _known.clear()


def redact(text: str) -> str:
    """Return ``text`` with registered secrets and token-shaped strings removed."""
    with _lock:
        known = sorted(_known, key=len, reverse=True)
    for value in known:
        text = text.replace(value, REDACTED)
    text = _TOKEN_PATTERNS[0].sub(REDACTED, text)
    text = _TOKEN_PATTERNS[1].sub(f"Bearer {REDACTED}", text)
    text = _TOKEN_PATTERNS[2].sub(lambda m: f"{m.group(1)}{REDACTED}", text)
    return text


class RedactingFilter(logging.Filter):
    """Logging filter that scrubs the message, args and any traceback text."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        # The traceback is now captured (scrubbed) in exc_text; drop the live
        # exception so no formatter re-renders it unscrubbed.
        record.exc_info = None
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True


def install_redaction(level: int = logging.INFO) -> None:
    """Ensure the root logger has a handler and every root handler redacts."""
    root = logging.getLogger()
    if not root.handlers:
        stream = logging.StreamHandler()
        stream.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(stream)
        root.setLevel(level)
    for handler in root.handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(RedactingFilter())
