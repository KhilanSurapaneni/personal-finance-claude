from pathlib import Path

import keyring
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from common.config import PlaidEnv
from db.models import Account, Institution, Item
from sync import secrets
from sync.linking import (
    DuplicateItemError,
    LinkMetadata,
    MixedEnvironmentError,
    find_duplicate,
    register_linked_item,
)
from sync.plaid_client import PlaidError
from tests.fakes import TOKEN, FakePlaid

ENV = PlaidEnv.SANDBOX
META = LinkMetadata("ins_3", "Chase", frozenset({"1111", "2222"}))


def link(session: Session, plaid: FakePlaid, meta: LinkMetadata | None = META) -> int:
    return register_linked_item(session, plaid, ENV, "public-sandbox-x", meta).item_id  # type: ignore[arg-type]


def test_happy_path_stores_item_accounts_and_token(session: Session) -> None:
    plaid = FakePlaid()
    item_id = link(session, plaid)

    item = session.get(Item, item_id)
    assert item is not None and item.status == "ok" and item.products == ["transactions"]
    assert item.consented_at is not None and item.consented_at.tzinfo is not None
    inst = session.get(Institution, item.institution_id)
    assert inst is not None and (inst.plaid_institution_id, inst.name) == ("ins_3", "Chase")
    accts = session.scalars(select(Account).where(Account.item_id == item_id)).all()
    assert {(a.mask, a.type) for a in accts} == {("1111", "depository"), ("2222", "credit")}
    assert secrets.get_access_token(item_id, ENV).get_secret_value() == TOKEN


def test_token_never_written_to_database(
    engine: Engine, session: Session, migrated_url: str
) -> None:
    link(session, FakePlaid())
    session.close()
    engine.dispose()  # checkpoint WAL into the main file
    db_path = Path(migrated_url.removeprefix("sqlite:///"))
    blob = b"".join(p.read_bytes() for p in db_path.parent.glob(db_path.name + "*"))
    assert TOKEN.encode() not in blob
    assert b"access-sandbox" not in blob


def test_duplicate_refused_before_exchange(session: Session) -> None:
    link(session, FakePlaid())
    plaid = FakePlaid(plaid_item_id="item_second")
    with pytest.raises(DuplicateItemError, match="update mode") as info:
        link(session, plaid, LinkMetadata("ins_3", "Chase", frozenset({"2222"})))
    assert "exchange_public_token" not in plaid.calls
    assert info.value.masks == {"2222"}
    assert len(session.scalars(select(Item)).all()) == 1


def test_same_institution_different_accounts_allowed(session: Session) -> None:
    link(session, FakePlaid())
    other = FakePlaid(
        plaid_item_id="item_joint",
        accounts=[
            {"account_id": "acc_joint", "name": "Joint", "mask": "9999", "type": "depository"}
        ],
    )
    link(session, other, LinkMetadata("ins_3", "Chase", frozenset({"9999"})))
    assert len(session.scalars(select(Item)).all()) == 2


def test_same_institution_unknown_masks_treated_as_duplicate(session: Session) -> None:
    link(session, FakePlaid())
    assert find_duplicate(session, "ins_3", []) is not None


def test_revoked_items_do_not_block(session: Session) -> None:
    item_id = link(session, FakePlaid())
    item = session.get(Item, item_id)
    assert item is not None
    item.status = "revoked"
    session.commit()
    assert find_duplicate(session, "ins_3", {"1111"}) is None


def test_exchange_error_leaves_nothing_behind(session: Session) -> None:
    plaid = FakePlaid(exchange_error=PlaidError("INVALID_INPUT", "INVALID_PUBLIC_TOKEN"))
    with pytest.raises(PlaidError):
        link(session, plaid)
    assert session.scalars(select(Item)).all() == []


def test_keychain_failure_rolls_back_item(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise keyring.errors.KeyringError("locked")

    monkeypatch.setattr(keyring, "set_password", boom)
    with pytest.raises(keyring.errors.KeyringError):
        link(session, FakePlaid())
    session.rollback()
    assert session.scalars(select(Item)).all() == []


def test_commit_failure_removes_stored_token(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_commit = session.commit
    calls = {"n": 0}

    def flaky_commit() -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("disk full")
        real_commit()

    monkeypatch.setattr(session, "commit", flaky_commit)
    with pytest.raises(RuntimeError, match="disk full"):
        link(session, FakePlaid())
    assert not secrets.has_access_token(1, ENV)


def test_metadata_optional_uses_item_lookup(session: Session) -> None:
    item_id = link(
        session, FakePlaid(institution_id="ins_109508", institution_name="First Platypus"), None
    )
    item = session.get(Item, item_id)
    assert item is not None
    inst = session.get(Institution, item.institution_id)
    assert inst is not None and inst.name == "First Platypus"


def test_unknown_account_type_and_long_mask_normalized(session: Session) -> None:
    plaid = FakePlaid(
        accounts=[{"account_id": "p1", "name": "Payroll", "mask": "001234", "type": "payroll"}]
    )
    item_id = link(session, plaid, None)
    (acct,) = session.scalars(select(Account).where(Account.item_id == item_id)).all()
    assert (acct.type, acct.mask) == ("other", "1234")


def test_item_records_its_environment(session: Session) -> None:
    item = session.get(Item, link(session, FakePlaid()))
    assert item is not None and item.plaid_env == "sandbox"


def test_refuses_to_mix_environments(session: Session) -> None:
    link(session, FakePlaid())
    plaid = FakePlaid(plaid_item_id="item_prod", institution_id="ins_9")
    with pytest.raises(MixedEnvironmentError, match="separate database"):
        register_linked_item(session, plaid, PlaidEnv.PRODUCTION, "public-production-x")  # type: ignore[arg-type]
    assert "exchange_public_token" not in plaid.calls


# --- Production plan slots (Trial: 10, never freed) -------------------------------

from sync.linking import ItemCapError, check_item_cap, items_used  # noqa: E402

PROD = PlaidEnv.PRODUCTION


def fill_slots(session: Session, n: int, revoked: int = 0) -> None:
    inst = Institution(plaid_institution_id="ins_fill", name="Filler")
    session.add(inst)
    session.flush()
    for i in range(n):
        session.add(
            Item(
                institution_id=inst.id,
                plaid_item_id=f"fill_{i}",
                plaid_env="production",
                status="revoked" if i < revoked else "ok",
            )
        )
    session.flush()


def test_cap_refuses_before_exchange_and_counts_revoked(session: Session) -> None:
    fill_slots(session, 10, revoked=4)  # removed Items still used their slot
    plaid = FakePlaid()
    with pytest.raises(ItemCapError, match="All 10"):
        register_linked_item(session, plaid, PROD, "public-production-x", META, item_cap=10)  # type: ignore[arg-type]
    assert plaid.calls == []  # no exchange → no access token, no slot burned
    assert items_used(session, PROD) == 10


def test_cap_allows_last_slot(session: Session) -> None:
    fill_slots(session, 9)
    linked = register_linked_item(
        session,
        FakePlaid(),
        PROD,
        "public-production-x",
        META,
        item_cap=10,  # type: ignore[arg-type]
    )
    assert linked.item_id and items_used(session, PROD) == 10


def test_cap_zero_means_unlimited_and_sandbox_is_uncapped(session: Session) -> None:
    fill_slots(session, 12)
    check_item_cap(session, PROD, 0)
    check_item_cap(session, PlaidEnv.SANDBOX, 10)
