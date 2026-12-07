"""Transfer rules (CLAUDE.md §6.1): positives and near-misses with realistic descriptors.

Amounts are cents, Plaid sign: positive = money out of that account.
"""

from __future__ import annotations

import datetime as dt
import random

import pytest

from sync.rules.transfers import Candidate, Match, is_issuer_payment, match_transfers

# account_id -> (type, institution_key, institution_name)
ACCOUNTS = {
    "CHK": (1, "depository", "ins_chase", "Chase"),
    "SAV": (2, "depository", "ins_chase", "Chase"),
    "CC_CHASE": (3, "credit", "ins_chase", "Chase"),
    "CC_CAPONE": (4, "credit", "ins_capone", "Capital One"),
    "VENMO": (5, "depository", "ins_venmo", "Venmo"),
    "FID": (6, "investment", "ins_fid", "Fidelity"),
    "BOA": (7, "depository", "ins_boa", "Bank of America"),
    "APPLE": (8, "credit", "ins_apple", "Apple Card"),
}
_ids = iter(range(1, 100_000))


def c(
    acct: str,
    cents: int,
    day: int,
    text: str,
    pfc: str | None = None,
    *,
    id: int | None = None,
) -> Candidate:
    aid, typ, inst, name = ACCOUNTS[acct]
    detailed = pfc
    primary = None
    if pfc:
        primary = next(
            p
            for p in (
                "TRANSFER_IN",
                "TRANSFER_OUT",
                "LOAN_PAYMENTS",
                "INCOME",
                "GENERAL_MERCHANDISE",
                "FOOD_AND_DRINK",
            )
            if pfc.startswith(p)
        )
    return Candidate(
        id=id if id is not None else next(_ids),
        account_id=aid,
        account_type=typ,
        institution_key=inst,
        institution_name=name,
        date=dt.date(2026, 11, 1) + dt.timedelta(days=day),
        amount_cents=cents,
        text=text.upper(),
        pfc_primary=primary,
        pfc_detailed=detailed,
    )


def by_rule(matches: list[Match]) -> dict[str, list[Match]]:
    out: dict[str, list[Match]] = {}
    for m in matches:
        out.setdefault(m.rule, []).append(m)
    return out


def linked_ids(matches: list[Match]) -> set[int]:
    return {i for m in matches for i in m.ids}


# ======================================================================== rule 1: card payments


@pytest.mark.parametrize(
    ("card", "out_text", "in_text"),
    [
        (
            "CC_CHASE",
            "CHASE CREDIT CRD AUTOPAY PPD ID: 4760039224",
            "AUTOMATIC PAYMENT - THANK YOU",
        ),
        ("CC_CAPONE", "CAPITAL ONE MOBILE PMT 230915 PPD", "CAPITAL ONE AUTOPAY PYMT"),
        ("APPLE", "APPLECARD GSBANK PAYMENT 2384729 WEB", "ACH DEPOSIT INTERNET TRANSFER"),
        ("CC_CHASE", "BA ELECTRONIC PAYMENT", "PAYMENT RECEIVED"),
        ("CC_CAPONE", "DISCOVER E-PAYMENT 8823 WEB ID", "INTERNET PAYMENT THANK YOU"),
    ],
)
def test_card_payment_by_issuer_descriptor(card: str, out_text: str, in_text: str) -> None:
    out = c("CHK", 125_000, 0, out_text)
    inn = c(card, -125_000, 2, in_text, "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
    (m,) = match_transfers([out, inn])
    assert (m.rule, m.out_id, m.in_id, m.confidence, m.kind) == (
        "card_payment",
        out.id,
        inn.id,
        "high",
        "transfer",
    )
    assert m.confirmed


def test_card_payment_by_card_side_pfc_only() -> None:
    out = c("CHK", 48_210, 0, "ONLINE TRANSFER REF #IB0X8")
    inn = c("CC_CAPONE", -48_210, 3, "ONLINE/MOBILE RECURRING", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
    assert by_rule(match_transfers([out, inn]))["card_payment"][0].ids == (out.id, inn.id)


def test_card_refund_never_pairs_with_bank_payment_of_same_amount() -> None:
    zelle = c("CHK", 70_000, 0, "ZELLE TO MORGAN LEE", "TRANSFER_OUT_ACCOUNT_TRANSFER")
    refund = c("CC_CHASE", -70_000, 1, "TARGET.COM", "GENERAL_MERCHANDISE_SUPERSTORES")
    assert match_transfers([zelle, refund]) == []


def test_card_payment_window_is_inclusive_of_five_days() -> None:
    out = c("CHK", 10_000, 0, "CHASE CREDIT CRD AUTOPAY")
    inn = c("CC_CHASE", -10_000, 5, "AUTOMATIC PAYMENT - THANK YOU")
    assert by_rule(match_transfers([out, inn])).keys() == {"card_payment"}


def test_near_miss_six_days_apart_is_not_paired() -> None:
    out = c("CHK", 10_000, 0, "CHASE CREDIT CRD AUTOPAY")
    inn = c("CC_CHASE", -10_000, 6, "AUTOMATIC PAYMENT - THANK YOU")
    assert "card_payment" not in by_rule(match_transfers([out, inn]))


def test_near_miss_same_amount_no_transfer_signal() -> None:
    """A $45 grocery run and a $45 card refund 2 days later are unrelated."""
    out = c("CHK", 4_500, 0, "TRADER JOE S #123 QPS", "FOOD_AND_DRINK_GROCERIES")
    inn = c("CC_CHASE", -4_500, 2, "AMAZON MKTPLACE REFUND", "GENERAL_MERCHANDISE_ONLINE")
    assert match_transfers([out, inn]) == []


def test_near_miss_issuer_name_on_a_purchase() -> None:
    """'DISCOVER' in a merchant name is not a payment to Discover."""
    out = c("CHK", 50_000, 0, "DISCOVER BOOKS & MUSIC #44 DEBIT CARD PURCHASE")
    inn = c("CC_CAPONE", -50_000, 1, "RETURN CREDIT DISCOVERY KIDS STORE")
    assert match_transfers([out, inn]) == []


def test_near_miss_partial_payment_amounts_differ() -> None:
    out = c("CHK", 125_000, 0, "CHASE CREDIT CRD AUTOPAY")
    inn = c("CC_CHASE", -100_000, 1, "AUTOMATIC PAYMENT - THANK YOU")
    assert "card_payment" not in by_rule(match_transfers([out, inn]))


def test_near_miss_wrong_direction() -> None:
    """Money into checking and out of the card is not a card payment."""
    out = c("CC_CHASE", 9_900, 0, "CHASE CREDIT CRD")
    inn = c("CHK", -9_900, 1, "CHASE CREDIT CRD REFUND")
    assert "card_payment" not in by_rule(match_transfers([out, inn]))


def test_two_equal_payments_pair_with_the_closest_dates() -> None:
    o1 = c("CHK", 20_000, 0, "CHASE CREDIT CRD AUTOPAY")
    o2 = c("CHK", 20_000, 10, "CHASE CREDIT CRD AUTOPAY")
    i1 = c("CC_CHASE", -20_000, 1, "AUTOMATIC PAYMENT - THANK YOU")
    i2 = c("CC_CHASE", -20_000, 11, "AUTOMATIC PAYMENT - THANK YOU")
    pairs = {(m.out_id, m.in_id) for m in match_transfers([i2, o2, i1, o1])}
    assert pairs == {(o1.id, i1.id), (o2.id, i2.id)}


# ======================================================================== rule 2: P2P


def test_p2p_bank_to_venmo_paired() -> None:
    bank = c("CHK", 5_000, 0, "VENMO PAYMENT 1023948576 WEB ID: 3264681992")
    wallet = c("VENMO", -5_000, 1, "Transfer from Chase checking")
    (m,) = match_transfers([bank, wallet])
    assert (m.rule, m.out_id, m.in_id, m.confidence) == ("p2p", bank.id, wallet.id, "high")


def test_p2p_venmo_cashout_paired_wallet_side_is_out() -> None:
    wallet = c("VENMO", 4_000, 0, "Standard transfer to bank")
    bank = c("CHK", -4_000, 1, "VENMO CASHOUT PPD ID: 5264681992")
    (m,) = match_transfers([bank, wallet])
    assert (m.rule, m.out_id, m.in_id) == ("p2p", wallet.id, bank.id)


@pytest.mark.parametrize(
    "text",
    ["VENMO PAYMENT 1023948576", "PAYPAL INST XFER 7J83K2", "PAYPAL TRANSFER PPD ID: PAYPALSD11"],
)
def test_p2p_unpaired_is_not_a_transfer(text: str) -> None:
    """Two-sides rule: until the Venmo/PayPal account is linked, it's income/spend."""
    assert match_transfers([c("CHK", 2_500, 0, text)]) == []


@pytest.mark.parametrize(
    ("acct", "text"),
    [
        # Real spend while the wallet side isn't linked (or has no matching payment):
        ("CC_CHASE", "VENMO* JOHN SMITH VISA DIRECT"),
        ("CHK", "PAYPAL *SPOTIFYUSA 4029357733"),
        ("CHK", "STEVENMOORE DESIGN LLC"),  # substring, not a word
    ],
)
def test_p2p_near_misses(acct: str, text: str) -> None:
    assert match_transfers([c(acct, 1_299, 0, text)]) == []


# ------------------------------------------------------------- rule 2b: P2P funding


def test_bank_funded_venmo_payment_counts_once() -> None:
    """Paying a friend from the bank: Venmo shows the payment, the bank shows the debit."""
    payment = c("VENMO", 2_500, 0, 'Chris Novak "Food"', "TRANSFER_OUT_TRANSFER_OUT_FROM_APPS")
    debit = c("CHK", 2_500, 2, "VENMO", "TRANSFER_OUT_TRANSFER_OUT_FROM_APPS")
    (m,) = match_transfers([payment, debit])
    assert (m.rule, m.out_id, m.in_id, m.kind) == ("p2p_funding", debit.id, None, "transfer")
    assert payment.id not in linked_ids([m])  # the payment itself stays spend


@pytest.mark.parametrize(
    ("acct", "text"),
    [
        ("CHK", "PAYPAL to ALEX RIVERA"),
        ("CC_CAPONE", "PAYPAL *MICROSOFT 4029357733"),  # card-funded PayPal checkout
        ("CC_CHASE", "VENMO* JOHN SMITH VISA DIRECT"),  # card-funded Venmo payment
    ],
)
def test_funding_from_bank_or_card(acct: str, text: str) -> None:
    payment = c("VENMO", 9_999, 0, "Payment to Microsoft Corporation")
    debit = c(acct, 9_999, 1, text)
    (m,) = match_transfers([payment, debit])
    assert (m.rule, m.out_id) == ("p2p_funding", debit.id)


def test_two_equal_payments_each_fund_one_debit() -> None:
    p1 = c("VENMO", 1_000, 0, "Lounge")
    p2 = c("VENMO", 1_000, 2, "Hhh")
    d1 = c("CHK", 1_000, 3, "VENMO")
    d2 = c("CHK", 1_000, 4, "VENMO")
    d3 = c("CHK", 1_000, 4, "VENMO")  # a third debit with no payment left: stays spend
    matches = match_transfers([p1, p2, d1, d2, d3])
    assert {m.out_id for m in matches} == {d1.id, d2.id}


@pytest.mark.parametrize(
    ("pay_day", "debit_day", "debit_cents", "text"),
    [
        (0, 6, 2_500, "VENMO"),  # wallet payment 6 days earlier: too old
        (3, 0, 2_500, "VENMO"),  # wallet payment 3 days after the debit
        (0, 1, 2_600, "VENMO"),  # amounts differ
        (0, 1, 2_500, "STEVENMOORE DESIGN"),  # not a Venmo/PayPal debit
    ],
)
def test_funding_near_misses(pay_day: int, debit_day: int, debit_cents: int, text: str) -> None:
    payment = c("VENMO", 2_500, pay_day, "Sam Okafor")
    assert match_transfers([payment, c("CHK", debit_cents, debit_day, text)]) == []


def test_top_up_pairs_as_p2p_not_funding() -> None:
    """Bank -> Venmo balance top-up has a wallet inflow; rule 2 takes it first."""
    debit = c("CHK", 5_000, 0, "VENMO PAYMENT 1023948576")
    top_up = c("VENMO", -5_000, 1, "Transfer from Chase checking")
    payment = c("VENMO", 5_000, 1, "Rent split")
    (m,) = match_transfers([debit, top_up, payment])
    assert (m.rule, m.in_id) == ("p2p", top_up.id)


# ------------------------------------------------- rule 2c: cash-outs before bank history


def _bank_history_from(day: int) -> Candidate:
    return c("CHK", 1_234, day, "TRADER JOE'S #123", "FOOD_AND_DRINK_GROCERIES")


@pytest.mark.parametrize(
    "text", ["Standard transfer", "Instant transfer", "Money Transfer to CAPITAL ONE N.A."]
)
def test_cashout_before_bank_history_is_a_transfer(text: str) -> None:
    cashout = c("VENMO", 4_000, 0, text, "TRANSFER_OUT_ACCOUNT_TRANSFER")
    (m,) = match_transfers([cashout, _bank_history_from(10)])
    assert (m.rule, m.out_id, m.in_id, m.kind) == (
        "p2p_cashout_before_history",
        cashout.id,
        None,
        "transfer",
    )


@pytest.mark.parametrize(
    ("day", "text", "pfc", "bank"),
    [
        (12, "Standard transfer", "TRANSFER_OUT_ACCOUNT_TRANSFER", True),  # bank history covers it
        (0, "Standard transfer", "TRANSFER_OUT_ACCOUNT_TRANSFER", False),  # no bank linked
        (0, 'Jamie "cashhh"', "TRANSFER_OUT_ACCOUNT_TRANSFER", True),  # payment to a person
        (0, "Standard transfer", "GENERAL_MERCHANDISE_OTHER", True),  # no transfer label
    ],
)
def test_cashout_near_misses(day: int, text: str, pfc: str, bank: bool) -> None:
    rows = [c("VENMO", 4_000, day, text, pfc)]
    if bank:
        rows.append(_bank_history_from(10))
    assert match_transfers(rows) == []


def test_cashout_inside_history_still_pairs_normally() -> None:
    cashout = c("VENMO", 4_000, 12, "Standard transfer", "TRANSFER_OUT_ACCOUNT_TRANSFER")
    deposit = c("CHK", -4_000, 13, "VENMO CASHOUT", "TRANSFER_IN_TRANSFER_IN_FROM_APPS")
    (m,) = match_transfers([cashout, deposit, _bank_history_from(10)])
    assert (m.rule, m.in_id) == ("p2p", deposit.id)


# ======================================================================== rule 3: brokerage


def test_brokerage_paired_contribution() -> None:
    out = c("CHK", 50_000, 0, "FID BKG SVC LLC MONEYLINE PPD")
    inn = c("FID", -50_000, 2, "CONTRIBUTION")
    (m,) = match_transfers([out, inn])
    assert (m.rule, m.ids, m.confidence, m.kind) == (
        "brokerage",
        (out.id, inn.id),
        "high",
        "investment",
    )


def test_brokerage_one_sided_by_description_and_pfc() -> None:
    out = c(
        "CHK",
        25_000,
        0,
        "FIDELITY INVESTMENTS TRANSFER",
        "TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS",
    )
    (m,) = match_transfers([out])
    assert (m.rule, m.in_id, m.confidence, m.kind) == ("brokerage", None, "medium", "investment")


def test_brokerage_near_miss_fidelity_name_without_transfer_signal() -> None:
    """A title-company payment mentioning FIDELITY isn't an investment."""
    assert match_transfers([c("CHK", 180_000, 0, "FIDELITY NATIONAL TITLE ESCROW")]) == []


def test_brokerage_near_miss_out_of_window() -> None:
    out = c("CHK", 50_000, 0, "FID BKG SVC LLC MONEYLINE")
    inn = c("FID", -50_000, 9, "CONTRIBUTION")
    assert "brokerage" not in by_rule(match_transfers([out, inn]))


def test_brokerage_near_miss_amount_match_without_signal() -> None:
    out = c("CHK", 12_000, 0, "ZELLE TO MOM")
    inn = c("FID", -12_000, 1, "DIVIDEND RECEIVED")
    assert match_transfers([out, inn]) == []


# ======================================================================== rule 4: internal


def test_internal_checking_to_savings_next_day() -> None:
    out = c("CHK", 20_000, 0, "ONLINE TRANSFER TO SAV ...1234", "TRANSFER_OUT_SAVINGS")
    inn = c("SAV", -20_000, 1, "ONLINE TRANSFER FROM CHK ...9876", "TRANSFER_IN_SAVINGS")
    (m,) = match_transfers([out, inn])
    assert (m.rule, m.ids, m.confidence) == ("internal", (out.id, inn.id), "high")


def test_internal_near_miss_different_institutions() -> None:
    out = c("CHK", 20_000, 0, "ONLINE TRANSFER", "TRANSFER_OUT_ACCOUNT_TRANSFER")
    inn = c("BOA", -20_000, 0, "DEPOSIT")
    assert match_transfers([out, inn]) == []


def test_internal_near_miss_same_account() -> None:
    """A Zelle out and a Zelle back for the same amount are two separate people."""
    out = c("CHK", 1_500, 0, "ZELLE TO PAT", "TRANSFER_OUT_ACCOUNT_TRANSFER")
    inn = c("CHK", -1_500, 0, "ZELLE FROM PAT", "TRANSFER_IN_ACCOUNT_TRANSFER")
    assert match_transfers([out, inn]) == []


def test_internal_near_miss_two_days_apart() -> None:
    out = c("CHK", 20_000, 0, "ONLINE TRANSFER TO SAV", "TRANSFER_OUT_SAVINGS")
    inn = c("SAV", -20_000, 2, "ONLINE TRANSFER FROM CHK", "TRANSFER_IN_SAVINGS")
    assert match_transfers([out, inn]) == []


def test_internal_near_miss_no_transfer_pfc() -> None:
    out = c("CHK", 3_000, 0, "CHECK #1042")
    inn = c("SAV", -3_000, 0, "DEPOSIT")
    assert match_transfers([out, inn]) == []


# ------------------------------------------------- one-sided card payments (card side)


@pytest.mark.parametrize(
    ("text", "pfc"),
    [
        ("BA ELECTRONIC PAYMENT", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"),
        ("BA ELECTRONIC PAYMENT", None),  # issuer descriptor alone
        ("PAYMENT RECEIVED", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"),  # PFC alone
        ("CAPITAL ONE MOBILE PYMT", None),
    ],
)
def test_unpaired_card_payment_is_a_transfer_not_a_refund(text: str, pfc: str | None) -> None:
    """The paying account's history starts later: only the card side exists."""
    pay = c("CC_CAPONE", -11_917, 0, text, pfc)
    (m,) = match_transfers([pay])
    assert (m.rule, m.out_id, m.in_id, m.kind) == (
        "card_payment_one_sided",
        pay.id,
        None,
        "transfer",
    )


@pytest.mark.parametrize(
    ("text", "pfc"),
    [
        ("AMAZON MKTPL REFUND", "GENERAL_MERCHANDISE_ONLINE_MARKETPLACES"),
        ("FABLETICS RETURN", "GENERAL_MERCHANDISE_CLOTHING_AND_ACCESSORIES"),
        ("CHASE PURCHASE RETURN POS 4411", None),  # issuer name on a purchase
    ],
)
def test_merchant_refunds_on_a_card_stay_refunds(text: str, pfc: str | None) -> None:
    assert match_transfers([c("CC_CHASE", -4_999, 0, text, pfc)]) == []


def test_card_payment_charge_side_is_not_one_sided() -> None:
    """Only money *in* on a card qualifies; a charge mentioning payment is spend."""
    assert match_transfers([c("CC_CHASE", 2_500, 0, "AUTOPAY PAYMENT")]) == []


def test_paired_card_payment_still_uses_the_pair_rule() -> None:
    out = c("CHK", 11_917, 0, "BK OF AMER VISA ONLINE PMT")
    inn = c("CC_CAPONE", -11_917, 1, "BA ELECTRONIC PAYMENT", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
    (m,) = match_transfers([out, inn])
    assert (m.rule, m.in_id) == ("card_payment", inn.id)


# ======================================================================== rule 5 + ordering


@pytest.mark.parametrize(
    ("cents", "text", "pfc"),
    [
        (6_000, "ZELLE PAYMENT TO JORDAN K", "TRANSFER_OUT_ACCOUNT_TRANSFER"),
        (-120_000, "ZELLE FROM JAMIE", "TRANSFER_IN_OTHER_TRANSFER_IN"),
        (-1_212_345, "WIRE DEPOSIT", "TRANSFER_IN_WIRE"),
        (42_183, "APPLECARD GSBANK PAYMENT", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"),  # card unlinked
    ],
)
def test_one_sided_movement_is_never_a_transfer(cents: int, text: str, pfc: str) -> None:
    assert match_transfers([c("CHK", cents, 0, text, pfc)]) == []


def test_mortgage_and_other_loan_payments_stay_spending() -> None:
    mortgage = c("CHK", 210_000, 0, "ROCKET MORTGAGE PAYMENT", "LOAN_PAYMENTS_MORTGAGE_PAYMENT")
    assert match_transfers([mortgage]) == []


def test_card_payment_rule_wins_over_internal() -> None:
    out = c("CHK", 30_000, 0, "CHASE CREDIT CRD AUTOPAY", "TRANSFER_OUT_ACCOUNT_TRANSFER")
    inn = c("CC_CHASE", -30_000, 0, "AUTOMATIC PAYMENT - THANK YOU", "TRANSFER_IN_ACCOUNT_TRANSFER")
    assert [m.rule for m in match_transfers([out, inn])] == ["card_payment"]


def test_each_transaction_linked_at_most_once() -> None:
    out = c("CHK", 10_000, 0, "CHASE CREDIT CRD AUTOPAY", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
    i1 = c("CC_CHASE", -10_000, 1, "AUTOMATIC PAYMENT - THANK YOU")
    i2 = c("CC_CAPONE", -10_000, 1, "CAPITAL ONE AUTOPAY PYMT")
    matches = match_transfers([out, i1, i2])
    flat = [i for m in matches for i in m.ids]
    assert len(flat) == len(set(flat))


def test_already_claimed_ids_are_skipped() -> None:
    out = c("CHK", 10_000, 0, "CHASE CREDIT CRD AUTOPAY")
    inn = c("CC_CHASE", -10_000, 1, "AUTOMATIC PAYMENT - THANK YOU")
    # The bank side is taken, so the card side stands alone as a one-sided payment.
    (m,) = match_transfers([out, inn], already_claimed={out.id})
    assert (m.rule, m.out_id, m.in_id) == ("card_payment_one_sided", inn.id, None)


def test_zero_amounts_ignored() -> None:
    assert match_transfers([c("CHK", 0, 0, "ONLINE TRANSFER", "TRANSFER_OUT_SAVINGS")]) == []


def test_result_is_deterministic_regardless_of_input_order() -> None:
    rows = [
        c("CHK", 20_000, 0, "CHASE CREDIT CRD AUTOPAY", id=1),
        c("CC_CHASE", -20_000, 1, "AUTOMATIC PAYMENT - THANK YOU", id=2),
        c("CHK", 20_000, 0, "ONLINE TRANSFER TO SAV", "TRANSFER_OUT_SAVINGS", id=3),
        c("SAV", -20_000, 0, "ONLINE TRANSFER FROM CHK", "TRANSFER_IN_SAVINGS", id=4),
        c("CHK", 5_000, 2, "VENMO PAYMENT 1023948576", id=5),
        c("VENMO", -5_000, 2, "TRANSFER FROM BANK", id=7),
        c("CHK", 6_000, 3, "ZELLE PAYMENT TO JORDAN", "TRANSFER_OUT_ACCOUNT_TRANSFER", id=6),
    ]
    expected = match_transfers(rows)
    rng = random.Random(42)  # noqa: S311 (deterministic shuffle, not crypto)
    for _ in range(20):
        shuffled = rows[:]
        rng.shuffle(shuffled)
        assert match_transfers(shuffled) == expected
    assert {m.rule for m in expected} == {"card_payment", "internal", "p2p"}


@pytest.mark.parametrize(
    "text",
    [
        "CHASE CREDIT CRD AUTOPAY PPD ID: 4760039224",
        "CAPITAL ONE MOBILE PMT",
        "APPLECARD GSBANK PAYMENT 2384729",
        "BA ELECTRONIC PAYMENT",
        "AUTOMATIC PAYMENT - THANK YOU",
        "PAYMENT THANK YOU-MOBILE",
        "AMEX EPAYMENT ACH PMT",
    ],
)
def test_issuer_payment_descriptors(text: str) -> None:
    assert is_issuer_payment(text)


@pytest.mark.parametrize(
    "text",
    [
        "DISCOVER BOOKS & MUSIC #44 DEBIT CARD PURCHASE",
        "CAPITAL ONE CAFE NYC",
        "CHASE BANK ATM WITHDRAWAL",
        "APPLE.COM/BILL",
        "POS PURCHASE CITI FIELD CONCESSIONS PAYMENT",
    ],
)
def test_not_issuer_payment_descriptors(text: str) -> None:
    assert not is_issuer_payment(text)
