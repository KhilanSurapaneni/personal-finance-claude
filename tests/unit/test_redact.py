import logging

import pytest

from common.redact import REDACTED, RedactingFilter, redact, register_secret

ACCESS = "access-sandbox-de3ce8ef-33f8-452c-a685-8671031fc0f6"
PUBLIC = "public-production-0f6a8c2d-1111-2222-3333-444455556666"
FAKE = "0123456789abcdef0123456789abcd"  # pragma: allowlist secret  # gitleaks:allow
SECRET_JSON = '{"secret": "' + FAKE + '", "x": 1}'


@pytest.mark.parametrize(
    "text",
    [
        f"token={ACCESS}",
        f"exchanging {PUBLIC} now",
        SECRET_JSON,
        "client_id=5f3c2a1b0e9d8c7b6a5f4e3d",
        "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
        "access_token: 'abcd1234efgh5678'",  # fake value  # gitleaks:allow
    ],
)
def test_token_shapes_redacted(text: str) -> None:
    out = redact(text)
    assert REDACTED in out
    for secret in (
        ACCESS,
        PUBLIC,
        "0123456789abcdef",
        "5f3c2a1b0e9d",  # pragma: allowlist secret
        "abcdefghijklmnop",
        "abcd1234",
    ):
        assert secret not in out


def test_registered_secret_redacted_anywhere() -> None:
    register_secret("supersecretvalue42")
    assert redact("prefix-supersecretvalue42-suffix") == f"prefix-{REDACTED}-suffix"


def test_short_values_not_registered() -> None:
    register_secret("abc")
    assert redact("abc abc") == "abc abc"


def test_ordinary_text_untouched() -> None:
    text = "Synced 42 transactions for item 3 (Chase) in 1.2s"
    assert redact(text) == text


def test_filter_scrubs_message_args_and_traceback(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("test.redact")
    handler = caplog.handler
    handler.addFilter(RedactingFilter())
    try:
        logger.warning("using %s", ACCESS)
        try:
            raise RuntimeError(f"boom with {ACCESS}")
        except RuntimeError:
            logger.exception("failed")
    finally:
        handler.removeFilter(handler.filters[-1])
    assert ACCESS not in caplog.text
    assert caplog.text.count(REDACTED) >= 2
    assert "RuntimeError" in caplog.text
