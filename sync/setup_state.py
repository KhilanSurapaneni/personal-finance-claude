"""Record setup facts only ``sync`` can know (Phase 6a, chunk 46).

The dashboard and Claude read them from ``setup_state`` (``db.queries.setup``)
to show the next setup step. Only yes/no answers are written, never a secret.
"""

from __future__ import annotations

import datetime as dt
import logging

from keyring.errors import KeyringError
from sqlalchemy.orm import Session

from common.config import PlaidEnv
from db.models import SetupState
from db.queries.setup import keys_key
from sync import secrets
from sync.secret_file import SecretFileError

log = logging.getLogger(__name__)


def record_plaid_keys(session: Session, now: dt.datetime) -> dict[PlaidEnv, bool]:
    """Write whether Plaid keys are stored, per environment. The caller commits.

    An environment whose store can't be read (e.g. a missing age key) is left
    as it was rather than recorded as missing.
    """
    found: dict[PlaidEnv, bool] = {}
    for env in PlaidEnv:
        try:
            found[env] = secrets.has_plaid_credentials(env)
        except (SecretFileError, KeyringError):
            log.warning("couldn't read the secret store to check %s keys", env.value)
            continue
        row = session.get(SetupState, keys_key(env.value))
        if row is None:
            session.add(SetupState(key=keys_key(env.value), done=found[env], checked_at=now))
        else:
            row.done = found[env]
            row.checked_at = now
    return found
