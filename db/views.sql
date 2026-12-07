-- Read-side views queried by the MCP tools (CLAUDE.md §5).
--
-- This file is the single source of truth for views. Alembic drops every view
-- before migrating and re-creates them from this file once the schema is at
-- head (see db/views.py and db/migrations/env.py), so view changes need no
-- migration of their own.
--
-- Rules for this file:
--   * Statements are separated by a semicolon at the end of a line.
--   * Portable SQL only (SQLite now, Postgres-compatible later): no julianday(),
--     strftime(), date('now'). Anything relative to "today" is computed in
--     Python in the owner's time zone, never in a view.
--   * Amounts are integer cents; positive = money out (Plaid convention).


-- Every live transaction, with account context and transfer-link details.
-- Excludes Plaid-removed rows, hidden accounts, and pending rows that a posted
-- row has already replaced (posted.pending_transaction_id = pending.plaid id).
CREATE VIEW v_ledger_all AS
SELECT
    t.id,
    t.account_id,
    COALESCE(a.display_name, a.name) AS account_name,
    a.mask                AS account_mask,
    a.type                AS account_type,
    a.subtype             AS account_subtype,
    a.item_id,
    inst.name             AS institution_name,
    t.date,
    t.authorized_date,
    t.amount_cents,
    t.iso_currency,
    t.merchant_name,
    t.raw_name,
    t.plaid_pfc_primary,
    t.plaid_pfc_detailed,
    t.payment_channel,
    t.pending,
    COALESCE(t.bucket, 'Everything else') AS bucket,
    COALESCE(t.kind, 'spend')             AS kind,
    t.kind IS NULL                        AS is_unclassified,
    -- Money received on a P2P wallet (Venmo, PayPal, ...) that isn't a transfer:
    -- possibly a friend paying the owner back (§6.2). Until split netting exists
    -- it is reported separately and does NOT reduce spend (spend stays gross).
    -- __P2P_WALLET_MATCH__ is filled in from the ledger rules' wallet names.
    (t.amount_cents < 0
     AND COALESCE(t.kind, 'spend') = 'refund'
     AND __P2P_WALLET_MATCH__)
                                          AS is_possible_reimbursement,
    tl.id                 AS transfer_link_id,
    tl.rule               AS transfer_rule,
    tl.confidence         AS transfer_confidence,
    tl.confirmed          AS transfer_confirmed
FROM transactions t
JOIN accounts a        ON a.id = t.account_id
JOIN items i           ON i.id = a.item_id
JOIN institutions inst ON inst.id = i.institution_id
LEFT JOIN transfer_links tl ON tl.out_txn_id = t.id OR tl.in_txn_id = t.id
WHERE t.removed_at IS NULL
  AND a.is_hidden = FALSE
  AND NOT (
        t.pending = TRUE
        AND EXISTS (
            SELECT 1 FROM transactions posted
            WHERE posted.pending_transaction_id = t.plaid_transaction_id
              AND posted.removed_at IS NULL
        )
  );


-- The default ledger: v_ledger_all minus transfers between the owner's own
-- accounts. Brokerage contributions (kind = investment) stay visible.
CREATE VIEW v_ledger AS
SELECT * FROM v_ledger_all
WHERE kind <> 'transfer';


-- Income vs. spend per calendar month and bucket (transfers excluded).
-- spend_cents nets merchant refunds against purchases, but not possible P2P
-- reimbursements (reported in reimbursement_cents); income_cents is positive.
CREATE VIEW v_monthly_cash_flow AS
SELECT
    SUBSTR(CAST(date AS TEXT), 1, 7) AS month,
    bucket,
    SUM(CASE WHEN kind IN ('spend', 'refund') AND NOT is_possible_reimbursement
             THEN amount_cents ELSE 0 END)                                   AS spend_cents,
    SUM(CASE WHEN is_possible_reimbursement THEN -amount_cents ELSE 0 END)  AS reimbursement_cents,
    SUM(CASE WHEN kind = 'income'     THEN -amount_cents ELSE 0 END)        AS income_cents,
    -- Contributions counted on the cash side only: once the brokerage is linked
    -- its matching inflow is also kind = investment and would cancel it out.
    SUM(CASE WHEN kind = 'investment' AND account_type NOT IN ('investment', 'brokerage')
             THEN amount_cents ELSE 0 END)                                 AS invested_cents,
    COUNT(*)                                                                AS txn_count,
    SUM(CASE WHEN pending = TRUE THEN 1 ELSE 0 END)                         AS pending_count
FROM v_ledger
GROUP BY SUBSTR(CAST(date AS TEXT), 1, 7), bucket;


-- Net worth for every date that has at least one snapshot. Each account
-- contributes its most recent snapshot on or before that date, so accounts
-- that weren't synced that day are carried forward rather than dropped.
-- Credit/loan balances are amounts owed (positive) and are subtracted.
CREATE VIEW v_net_worth_daily AS
WITH snapshot_dates AS (
    SELECT DISTINCT date FROM balance_snapshots
),
latest AS (
    SELECT d.date AS as_of, a.type, s.current_cents
    FROM snapshot_dates d
    JOIN balance_snapshots s
      ON s.date = (
            SELECT MAX(s2.date) FROM balance_snapshots s2
            WHERE s2.account_id = s.account_id AND s2.date <= d.date
         )
    JOIN accounts a ON a.id = s.account_id
    WHERE a.is_hidden = FALSE
      AND s.current_cents IS NOT NULL
)
SELECT
    as_of AS date,
    SUM(CASE WHEN type = 'depository' THEN current_cents ELSE 0 END)              AS cash_cents,
    SUM(CASE WHEN type IN ('credit', 'loan') THEN current_cents ELSE 0 END)       AS owed_cents,
    SUM(CASE WHEN type IN ('investment', 'brokerage') THEN current_cents ELSE 0 END) AS invested_cents,
    SUM(CASE WHEN type IN ('credit', 'loan') THEN -current_cents ELSE current_cents END) AS net_worth_cents,
    COUNT(*) AS account_count
FROM latest
GROUP BY as_of;


-- Candidate monthly recurring charges: same merchant on the same account in
-- 3+ distinct months with amounts within +/-10% of the mean. Deliberately
-- simple (Phase 1). Callers filter out stale ones using last_date and compute
-- next_date in Python. avg_cents is rounded to whole cents.
CREATE VIEW v_recurring AS
SELECT
    account_id,
    account_name,
    account_mask,
    UPPER(TRIM(COALESCE(merchant_name, raw_name))) AS merchant_key,
    MAX(COALESCE(merchant_name, raw_name))         AS merchant_display,
    bucket,
    COUNT(*)                                       AS occurrences,
    COUNT(DISTINCT SUBSTR(CAST(date AS TEXT), 1, 7)) AS distinct_months,
    MIN(amount_cents)                              AS min_cents,
    MAX(amount_cents)                              AS max_cents,
    CAST(ROUND(AVG(amount_cents)) AS BIGINT)       AS avg_cents,
    MIN(date)                                      AS first_date,
    MAX(date)                                      AS last_date
FROM v_ledger
WHERE kind = 'spend'
  AND pending = FALSE
  AND amount_cents > 0
  AND COALESCE(merchant_name, raw_name) IS NOT NULL
GROUP BY account_id, account_name, account_mask,
         UPPER(TRIM(COALESCE(merchant_name, raw_name))), bucket
HAVING COUNT(DISTINCT SUBSTR(CAST(date AS TEXT), 1, 7)) >= 3
   AND MAX(amount_cents) <= AVG(amount_cents) * 1.1
   AND MIN(amount_cents) >= AVG(amount_cents) * 0.9;
