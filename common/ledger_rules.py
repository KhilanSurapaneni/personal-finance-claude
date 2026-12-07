"""Institution-specific text patterns used by the ledger rules (CLAUDE.md §6.1, §14).

The transfer rules are generic; only the words that identify a card payment,
a P2P wallet or a brokerage depend on which banks an owner uses. Those words
live here, in one place:

- ``card_issuers``: issuer names (regex) that, followed by a payment word
  ("PAYMENT", "AUTOPAY", ...), mark a card payment.
- ``card_payment_phrases``: whole phrases (regex) that mark a card payment on
  their own ("PAYMENT - THANK YOU").
- ``p2p_wallets``: P2P wallet names (plain words, e.g. ``VENMO``). An
  institution whose name contains one is a wallet; a bank or card debit that
  mentions one may have funded a wallet payment.
- ``p2p_bank_transfers``: bank-side descriptions (regex) of money moving to or
  from a wallet.
- ``p2p_cashouts``: wallet-side descriptions (regex) of moving the balance out
  to a bank.
- ``brokerages``: brokerage names (regex) for contributions.

Patterns run against upper-cased "merchant + description" text. The defaults
below cover common US issuers and wallets and are what every install gets.
To change them, copy ``ledger_rules.example.toml`` (the same defaults), edit
it, and point ``LEDGER_RULES_FILE`` at it. A key in the file replaces that
default list; keys left out keep the default.

This module only reads a TOML file and compiles regexes: no secrets, no I/O
beyond the one file, so ``sync``, ``db`` and the read-only servers can all use it.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Any

PAYMENT_WORD = r"(?:PAYMENT|PMT|PYMT|PYMNT|AUTOPAY|AUTO\s*PAY|EPAY|E-PAYMENT)"
_WALLET_NAME = re.compile(r"^[A-Z0-9][A-Z0-9 .&-]*$")


@dataclass(frozen=True)
class LedgerRules:
    """The text patterns for one install. Build with ``load_rules``."""

    card_issuers: tuple[str, ...] = (
        r"CAPITAL\s*ONE",
        r"DISCOVER",
        r"APPLECARD",
        r"APPLE\s+CARD",
        r"CHASE",
        r"CITI",
        r"AMEX",
        r"AMERICAN\s+EXPRESS",
        r"BARCLAYCARD",
        r"WELLS\s+FARGO",
        r"SYNCHRONY",
        r"BK\s+OF\s+AMER",
        r"BANK\s+OF\s+AMERICA",
    )
    card_payment_phrases: tuple[str, ...] = (
        r"\bAPPLECARD\s+GSBANK\b",
        r"\bBA\s+ELECTRONIC\s+PAYMENT\b",
        r"\bCHASE\s+CREDIT\s+CRD\b",
        r"\bPAYMENT\s*[-,]?\s*THANK\s*YOU\b",
        r"\bAUTOMATIC\s+PAYMENT\b",
        r"\bAUTOPAY\s+PAYMENT\b",
        r"\bCREDIT\s+CARD\s+\d{0,4}\s*PAYMENT\b",
    )
    p2p_wallets: tuple[str, ...] = ("VENMO", "PAYPAL")
    p2p_bank_transfers: tuple[str, ...] = (
        r"\bVENMO\b",
        r"\bPAYPAL\s+INST\s+XFER\b",
        r"\bPAYPAL\s+TRANSFER\b",
    )
    p2p_cashouts: tuple[str, ...] = (
        r"^(?:STANDARD|INSTANT)\s+TRANSFER\b",
        r"\bMONEY\s+TRANSFER\s+TO\b",
        r"\bTRANSFER\s+TO\s+BANK\b",
    )
    brokerages: tuple[str, ...] = (r"\bFIDELITY\b", r"\bFID\s+BKG\s+SVC\b")

    def __post_init__(self) -> None:
        for f in fields(self):
            values = getattr(self, f.name)
            if not isinstance(values, tuple) or not all(isinstance(v, str) for v in values):
                raise ValueError(f"ledger rules: {f.name} must be a list of strings")
            if f.name == "p2p_wallets":
                for v in values:
                    if not _WALLET_NAME.match(v):
                        raise ValueError(
                            f"ledger rules: p2p_wallets entry {v!r} must be upper-case "
                            "letters, digits, spaces, '.', '&' or '-'"
                        )
                continue
            for v in values:
                try:
                    re.compile(v)
                except re.error as exc:
                    raise ValueError(
                        f"ledger rules: bad pattern in {f.name}: {v!r} ({exc})"
                    ) from exc

    # --- compiled forms -----------------------------------------------------------

    @cached_property
    def issuer_payment(self) -> re.Pattern[str]:
        """Text that reads like a payment to a card issuer."""
        parts = list(self.card_payment_phrases)
        if self.card_issuers:
            names = "|".join(self.card_issuers)
            parts.insert(0, r"\b(?:" + names + r")\b.*\b" + PAYMENT_WORD + r"\b")
        return _any(parts)

    @cached_property
    def p2p_bank(self) -> re.Pattern[str]:
        """Bank-side description of money moving to or from a wallet."""
        return _any(self.p2p_bank_transfers)

    @cached_property
    def p2p_wallet(self) -> re.Pattern[str]:
        """A wallet's name as a word: wallet institutions and wallet-funding debits."""
        if not self.p2p_wallets:
            return _NEVER
        return re.compile(r"\b(?:" + "|".join(_word(w) for w in self.p2p_wallets) + r")\b")

    @cached_property
    def p2p_cashout(self) -> re.Pattern[str]:
        """Wallet-side description of a cash-out to a bank."""
        return _any(self.p2p_cashouts)

    @cached_property
    def brokerage(self) -> re.Pattern[str]:
        """A brokerage's name."""
        return _any(self.brokerages)

    def wallet_sql(self, column: str) -> str:
        """SQL that is true when ``column`` (an institution name) names a wallet."""
        if not self.p2p_wallets:
            return "FALSE"
        likes = [f"UPPER({column}) LIKE '%{w}%'" for w in self.p2p_wallets]
        return "(" + " OR ".join(likes) + ")"


_NEVER = re.compile(r"(?!)")


def _any(patterns: list[str] | tuple[str, ...]) -> re.Pattern[str]:
    """One regex matching any of ``patterns`` (never matches when there are none)."""
    if not patterns:
        return _NEVER
    return re.compile("(?:" + "|".join(patterns) + ")")


def _word(name: str) -> str:
    return r"\s+".join(re.escape(part) for part in name.split())


# TOML layout: [section] key -> LedgerRules field.
_FILE_KEYS: dict[str, dict[str, str]] = {
    "card_payments": {"issuers": "card_issuers", "phrases": "card_payment_phrases"},
    "p2p": {
        "wallets": "p2p_wallets",
        "bank_transfers": "p2p_bank_transfers",
        "cashouts": "p2p_cashouts",
    },
    "brokerage": {"names": "brokerages"},
}


def rules_from_mapping(data: dict[str, Any]) -> LedgerRules:
    """Build rules from parsed TOML; unknown sections or keys are an error."""
    values: dict[str, tuple[str, ...]] = {}
    for section, body in data.items():
        keys = _FILE_KEYS.get(section)
        if keys is None or not isinstance(body, dict):
            raise ValueError(f"ledger rules: unknown section [{section}]")
        for key, value in body.items():
            if key not in keys:
                raise ValueError(f"ledger rules: unknown key {key!r} in [{section}]")
            if not isinstance(value, list):
                raise ValueError(f"ledger rules: [{section}] {key} must be a list")
            values[keys[key]] = tuple(value)
    return LedgerRules(**values)


def load_rules(path: str | Path | None) -> LedgerRules:
    """The defaults, or the defaults overridden by the TOML file at ``path``."""
    if not path:
        return LedgerRules()
    file = Path(path).expanduser()
    if not file.is_file():
        raise ValueError(f"LEDGER_RULES_FILE not found: {file}")
    with file.open("rb") as fh:
        try:
            data = tomllib.load(fh)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"ledger rules: {file} is not valid TOML ({exc})") from exc
    return rules_from_mapping(data)


_override: list[LedgerRules] = []


@lru_cache(maxsize=1)
def _configured() -> LedgerRules:
    # Its own Settings(), not the cached get_settings(): reading the rules (e.g.
    # while building views) must never freeze the process settings early.
    from common.config import Settings

    return load_rules(Settings().ledger_rules_file)


def current_rules() -> LedgerRules:
    """The rules for this process (``LEDGER_RULES_FILE``, else the defaults)."""
    return _override[-1] if _override else _configured()


@contextmanager
def use_rules(rules: LedgerRules) -> Iterator[LedgerRules]:
    """Use ``rules`` instead of the configured ones inside the block (tests, tools)."""
    _override.append(rules)
    try:
        yield rules
    finally:
        _override.pop()
