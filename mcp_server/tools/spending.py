"""search_transactions, cash_flow, recurring_charges."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from common.config import month_start
from db.models import BUCKETS
from db.queries import ledger, overview, spending
from mcp_server.tools._common import (
    ToolEnv,
    ToolInputError,
    add_months,
    envelope,
    parse_date,
    usd,
)
from mcp_server.untrusted import untrusted

DEFAULT_LIMIT = 50
MAX_QUERY_LEN = 100


def _cents(dollars: float | None, name: str) -> int | None:
    if dollars is None:
        return None
    if dollars < 0:
        raise ToolInputError(f"{name} is a magnitude and can't be negative")
    return round(dollars * 100)


def search_transactions(
    env: ToolEnv,
    start: str,
    end: str,
    query: str | None = None,
    bucket: str | None = None,
    account_id: int | None = None,
    min_usd: float | None = None,
    max_usd: float | None = None,
    include_transfers: bool = False,
    limit: int = DEFAULT_LIMIT,
    plaid_category: str | None = None,
) -> dict[str, Any]:
    """Filtered transactions (newest first) with totals over every match."""
    if bucket is not None and not env.categories:
        raise ToolInputError(
            "categories aren't set up yet; filter with query or plaid_category instead"
        )
    f = ledger.TxnFilter(
        start=parse_date(start, "start"),
        end=parse_date(end, "end"),
        query=(query or "").strip()[:MAX_QUERY_LEN] or None,
        bucket=bucket,
        plaid_category=(plaid_category or "").strip()[:MAX_QUERY_LEN] or None,
        account_id=account_id,
        min_cents=_cents(min_usd, "min_usd"),
        max_cents=_cents(max_usd, "max_usd"),
        include_transfers=include_transfers,
    )
    if f.start > f.end:
        raise ToolInputError("start is after end")
    if bucket is not None and bucket not in BUCKETS:
        raise ToolInputError(f"bucket must be one of {', '.join(BUCKETS)}")
    if not 1 <= limit <= ledger.HARD_LIMIT:
        raise ToolInputError(f"limit must be between 1 and {ledger.HARD_LIMIT}")

    with env.session_factory() as s:
        rows, totals = ledger.search(s, f, limit)
        txns = []
        for r in rows:
            item: dict[str, Any] = {
                "id": r["id"],
                "date": str(r["date"]),
                "amount_usd": usd(abs(r["amount_cents"])),
                "direction": "out" if r["amount_cents"] > 0 else "in",
                "kind": r["kind"],
                "plaid_category": r["plaid_pfc_detailed"] or r["plaid_pfc_primary"],
                "account": f"{r['account_name']} …{r['account_mask'] or '----'}",
                "account_id": r["account_id"],
                "institution": r["institution_name"],
                "pending": bool(r["pending"]),
                "untrusted_text": untrusted(merchant=r["merchant_name"], description=r["raw_name"]),
            }
            if env.categories:
                item["bucket"] = r["bucket"]
            if r["transfer_rule"] is not None:
                item["transfer"] = {
                    "rule": r["transfer_rule"],
                    "confirmed": bool(r["transfer_confirmed"]),
                }
            if r["is_possible_reimbursement"]:
                item["possible_reimbursement"] = True
            txns.append(item)
        count = totals["count"]
        return envelope(
            s,
            env,
            {
                "filters": {
                    "start": f.start.isoformat(),
                    "end": f.end.isoformat(),
                    "query": f.query,
                    "bucket": bucket,
                    "plaid_category": f.plaid_category,
                    "account_id": account_id,
                    "min_usd": min_usd,
                    "max_usd": max_usd,
                    "include_transfers": include_transfers,
                },
                "totals": {
                    "matches": count,
                    "returned": len(txns),
                    "truncated": count > len(txns),
                    "money_out_usd": usd(totals["out_cents"]),
                    "money_in_usd": usd(totals["in_cents"]),
                    "net_spend_usd": usd(totals["net_spend_cents"]),
                    "possible_reimbursements_usd": usd(totals["reimbursement_cents"]),
                    "pending": totals["pending_count"],
                    "unconfirmed_transfers": totals["unconfirmed_transfer_count"],
                },
                "transactions": txns,
            },
        )


def cash_flow(env: ToolEnv, months: int = 6, group_by: str = "month") -> dict[str, Any]:
    """Income vs. spend per calendar month (current month is partial)."""
    if not 1 <= months <= 36:
        raise ToolInputError("months must be between 1 and 36")
    if group_by not in ("bucket", "month"):
        raise ToolInputError("group_by must be 'bucket' or 'month'")
    if group_by == "bucket" and not env.categories:
        raise ToolInputError("categories aren't set up yet; use group_by='month'")
    today = env.today
    current = today.strftime("%Y-%m")
    first = month_start(add_months(today, -(months - 1)))
    month_keys = [add_months(first, i).strftime("%Y-%m") for i in range(months)]

    with env.session_factory() as s:
        rows = ledger.monthly_cash_flow(s, first.strftime("%Y-%m"))
        per: dict[str, dict[str, Any]] = {
            m: {"spend": 0, "income": 0, "invested": 0, "reimb": 0, "buckets": defaultdict(int)}
            for m in month_keys
        }
        for r in rows:
            m = per.get(r["month"])
            if m is None:
                continue
            m["spend"] += r["spend_cents"]
            m["income"] += r["income_cents"]
            m["invested"] += r["invested_cents"]
            m["reimb"] += r["reimbursement_cents"]
            if r["spend_cents"]:
                m["buckets"][r["bucket"]] += r["spend_cents"]
        out = []
        for key in month_keys:
            m = per[key]
            entry: dict[str, Any] = {
                "month": key,
                "partial": key == current,
                "income_usd": usd(m["income"]),
                "net_spend_usd": usd(m["spend"]),
                "net_usd": usd(m["income"] - m["spend"]),
                "invested_usd": usd(m["invested"]),
                "possible_reimbursements_usd": usd(m["reimb"]),
            }
            if group_by == "bucket":
                entry["spend_by_bucket_usd"] = {b: usd(c) for b, c in sorted(m["buckets"].items())}
            out.append(entry)
        full = [per[k] for k in month_keys if k != current]
        tot_income = sum(m["income"] for m in per.values())
        tot_spend = sum(m["spend"] for m in per.values())
        return envelope(
            s,
            env,
            {
                "months": out,
                "totals": {
                    "income_usd": usd(tot_income),
                    "net_spend_usd": usd(tot_spend),
                    "net_usd": usd(tot_income - tot_spend),
                    "avg_monthly_spend_full_months_usd": usd(
                        round(sum(m["spend"] for m in full) / len(full))
                    )
                    if full
                    else None,
                },
                "note": "Spend is net of refunds; transfers between own accounts excluded; "
                "investment contributions are reported separately from spend.",
            },
        )


def recurring_charges(env: ToolEnv) -> dict[str, Any]:
    """Likely subscriptions and monthly bills that are still active."""
    with env.session_factory() as s:
        found = spending.recurring_charges(s, env.today)
        charges = [
            {
                "cadence": "monthly",
                "amount_usd": usd(r.avg_cents),
                "range_usd": [usd(r.min_cents), usd(r.max_cents)],
                "account": f"{r.account_name} …{r.account_mask or '----'}",
                "months_seen": r.months_seen,
                "last_date": r.last_date.isoformat(),
                "next_expected_date": r.next_date.isoformat(),
                "untrusted_text": untrusted(merchant=r.merchant),
            }
            for r in found
        ]
        monthly = sum(r.avg_cents for r in found)
        changes = [
            {
                "change": c.kind,
                "summary": c.summary,
                "date": c.date.isoformat(),
                "amount_usd": usd(c.amount_cents),
                "previous_usd": usd(c.previous_cents),
                "change_usd": usd(c.change_cents),
                "account": f"{c.account_name} …{c.account_mask or '----'}",
                "untrusted_text": untrusted(merchant=c.merchant),
            }
            for c in spending.subscription_changes(s, env.today)
        ]
        return envelope(
            s,
            env,
            {
                "charges": charges,
                "count": len(charges),
                "changes": changes,
                "changes_note": "Subscription watch: new monthly charges (started in the "
                "last ~2 months), price changes vs. the previous charge, and steady monthly "
                "charges that stopped. Estimates from the owner's transactions.",
                "monthly_total_usd": usd(monthly),
                "annualized_usd": usd(monthly * 12),
                "note": "Detected from 3+ months of similar charges at the same merchant; "
                "next dates are estimates.",
            },
        )


def spending_by_category(
    env: ToolEnv, start: str, end: str, level: str = "primary"
) -> dict[str, Any]:
    """Net spend grouped by Plaid's own category labels, largest first."""
    first, last = parse_date(start, "start"), parse_date(end, "end")
    if first > last:
        raise ToolInputError("start is after end")
    if level not in ("primary", "detailed"):
        raise ToolInputError("level must be 'primary' or 'detailed'")
    with env.session_factory() as s:
        bd = overview.spend_by_category(s, first, last, level)
        return envelope(
            s,
            env,
            {
                "start": first.isoformat(),
                "end": last.isoformat(),
                "level": level,
                "total_net_spend_usd": usd(bd.total_cents),
                "categories": [
                    {
                        "plaid_category": c.category,
                        "net_spend_usd": usd(c.spend_cents),
                        "share_pct": c.share_pct,
                        "transactions": c.transactions,
                        "refunds": c.refunds,
                    }
                    for c in bd.categories
                ],
                "note": "Plaid's category labels, not the app's own categories (not set up "
                "yet). Spend is net of merchant refunds; transfers and possible "
                "reimbursements excluded.",
            },
        )
