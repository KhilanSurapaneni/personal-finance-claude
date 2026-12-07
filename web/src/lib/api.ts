/** Typed, read-only calls to the dashboard API (same origin, GET only). */

import { markResponse } from './connection.svelte.ts';
import { OFFLINE_HEADER } from './offline.ts';

export class ApiError extends Error {
	constructor(
		message: string,
		readonly status: number | null
	) {
		super(message);
	}
}

/** Freshness notes every screen shows, the same ones Claude gets (CLAUDE.md §8.1). */
export interface Meta {
	as_of: string | null;
	data_quality: string[];
}

/** One setup step for a fresh install (`command` is null once done). */
export interface SetupStep {
	key: 'keys' | 'database' | 'link' | 'first_sync';
	title: string;
	done: boolean;
	detail: string;
	command: string | null;
}

/** Setup progress: `ready` once at least one account has synced (CLAUDE.md §2, Phase 6a). */
export interface Setup {
	stage: 'keys' | 'link' | 'first_sync' | 'ready';
	ready: boolean;
	next_step: SetupStep | null;
	steps: SetupStep[];
	/** The command that walks through every step (`sync.cli setup`). */
	wizard: string;
}

export interface Health extends Meta {
	status: 'ok';
	mode: 'real' | 'demo';
	setup: Setup;
	/** Things waiting for the owner, for badges. */
	to_review: { facts: number; transfers?: number };
}

export async function getJson<T>(
	path: `/api/${string}`,
	fetcher: typeof fetch = fetch
): Promise<T> {
	let response: Response;
	try {
		response = await fetcher(path, { headers: { Accept: 'application/json' } });
	} catch {
		throw new ApiError("Can't reach your Mac. Is it awake and on Tailscale?", null);
	}
	if (!response.ok)
		throw new ApiError(`The dashboard API answered ${response.status}.`, response.status);
	markResponse(response.headers.get(OFFLINE_HEADER));
	return (await response.json()) as T;
}

/** Header every dashboard action carries; the API refuses a POST without it (a plain
 * form or another site can't add it). */
export const ACTION_HEADER = 'X-Finance-Action';

/**
 * Send one of the owner's actions (approve a fact, decide a transfer). Never
 * queued or retried: the service worker leaves POSTs alone, and a failure
 * means nothing was changed.
 */
export async function postAction<T>(
	path: `/api/${string}`,
	body: Record<string, unknown> = {},
	fetcher: typeof fetch = fetch
): Promise<T> {
	let response: Response;
	try {
		response = await fetcher(path, {
			method: 'POST',
			credentials: 'same-origin',
			headers: {
				Accept: 'application/json',
				'Content-Type': 'application/json',
				[ACTION_HEADER]: '1'
			},
			body: JSON.stringify(body)
		});
	} catch {
		throw new ApiError("Can't reach your Mac, so nothing was changed.", null);
	}
	if (!response.ok) {
		const detail: unknown = await response
			.json()
			.then((b: { detail?: unknown }) => b.detail)
			.catch(() => null);
		throw new ApiError(
			typeof detail === 'string' ? `Not changed: ${detail}.` : `Not changed (${response.status}).`,
			response.status
		);
	}
	return (await response.json()) as T;
}

/** One day's balances; every amount is integer cents (credit owed is positive). */
export interface NetWorthPoint {
	date: string;
	net_worth_cents: number;
	cash_cents: number;
	owed_cents: number;
	invested_cents: number;
	accounts_counted: number;
}

export interface CategorySpend {
	category: string;
	spend_cents: number;
	share_pct: number | null;
	transactions: number;
	refunds: number;
}

/** `/api/overview`: the same figures as Claude's get_overview and spending_by_category. */
export interface Overview extends Meta {
	balances: NetWorthPoint | null;
	month_to_date: {
		start: string;
		end: string;
		spend_cents: number;
		income_cents: number;
		net_cents: number;
		invested_cents: number;
		possible_reimbursements_cents: number;
		pending_count: number;
		categories_total_cents: number;
		categories: CategorySpend[];
	};
	notes: string[];
}

export type NetWorthRange = '3m' | '6m' | '12m' | 'all';

/** `/api/net-worth`: every snapshot day in the range, oldest first. */
export interface NetWorth extends Meta {
	range: NetWorthRange;
	since: string | null;
	points: NetWorthPoint[];
	change_cents: number | null;
}

/** `/api/...?a=1&b=x`, leaving out empty values. */
export function withQuery(
	path: `/api/${string}`,
	params: Record<string, string | number | boolean | null | undefined>
): `/api/${string}` {
	const q = new URLSearchParams();
	for (const [k, v] of Object.entries(params)) {
		if (v === null || v === undefined || v === '' || v === false) continue;
		q.set(k, String(v));
	}
	const s = q.toString();
	return s ? `${path}?${s}` : path;
}

export interface MonthSpend {
	month: string;
	start: string;
	end: string;
	partial: boolean;
	total_cents: number;
	categories: CategorySpend[];
}

export interface SpendingMonths extends Meta {
	months: MonthSpend[];
}

/** One ledger row; `merchant`/`description` are third-party text (plain text only). */
export interface Transaction {
	id: number;
	date: string;
	amount_cents: number;
	kind: 'spend' | 'income' | 'refund' | 'investment' | 'transfer';
	category: string;
	account_id: number;
	account: string;
	institution: string;
	pending: boolean;
	possible_reimbursement: boolean;
	merchant: string | null;
	description: string | null;
}

export interface Transactions extends Meta {
	filters: { start: string; end: string };
	totals: {
		matches: number;
		returned: number;
		out_cents: number;
		in_cents: number;
		net_spend_cents: number;
		possible_reimbursements_cents: number;
		pending: number;
	};
	transactions: Transaction[];
}

export interface RecurringCharge {
	merchant: string | null;
	account: string;
	amount_cents: number;
	min_cents: number;
	max_cents: number;
	months_seen: number;
	last_date: string;
	next_date: string;
}

export type SubscriptionChangeKind = 'new' | 'price_up' | 'price_down' | 'stopped';

export interface SubscriptionChange {
	change: SubscriptionChangeKind;
	merchant: string | null;
	account: string;
	date: string;
	amount_cents: number;
	previous_cents: number | null;
	change_cents: number | null;
}

export interface Recurring extends Meta {
	charges: RecurringCharge[];
	monthly_total_cents: number;
	annualized_cents: number;
	changes: SubscriptionChange[];
}

export interface AccountRef {
	id: number;
	item_id: number;
	name: string | null;
	mask: string | null;
	type: string;
	subtype: string | null;
	institution: string;
	balance_date: string | null;
	current_cents: number | null;
	available_cents: number | null;
	limit_cents: number | null;
	/** Credit and loans: the balance is money owed. */
	is_liability: boolean;
}

export interface Connection {
	item_id: number;
	institution: string;
	status: 'ok' | 'needs_attention' | 'revoked';
	source: 'plaid' | 'csv';
	accounts: number;
	last_synced_at: string | null;
	/** Plaid's short error code, e.g. ITEM_LOGIN_REQUIRED. */
	last_error: string | null;
	consent_expires_on: string | null;
	data_through: string | null;
	last_run: {
		started_at: string | null;
		finished_at: string | null;
		added: number;
		modified: number;
		removed: number;
		error: string | null;
	} | null;
	fix: {
		kind: 'relink' | 'gone' | 'consent' | 'import';
		message: string;
		command: string | null;
	} | null;
}

/** `/api/accounts`: balances (as Claude's get_accounts) and each connection's health. */
export interface BackupInfo {
	supported: boolean;
	last_at: string | null;
	count: number;
	stale: boolean;
	command: string;
}

export interface Accounts extends Meta {
	accounts: AccountRef[];
	connections: Connection[];
	backup: BackupInfo;
}

export interface Fact {
	id: number;
	topic: 'income' | 'fixed_costs' | 'goals' | 'planned_expenses' | 'preferences';
	subject: string;
	/** Plain text only; a pending fact may have been proposed from third-party text. */
	fact: string | null;
	confidence: string;
	proposed_by: 'claude' | 'owner';
	event_date: string | null;
	proposed_on: string | null;
	approved_on: string | null;
	/** Who approved it: you (CLI) or Claude, when you asked it in chat. */
	approved_by: 'owner' | 'claude' | null;
	expires_on: string | null;
}

/** `/api/profile`: active facts (as Claude's get_profile) and pending proposals. */
export interface Profile extends Meta {
	active: Fact[];
	pending: Fact[];
	review_command: string;
}

export interface FactResult {
	id: number;
	status: 'active' | 'rejected';
	superseded?: number[];
}

export interface Position {
	account_id: number;
	account: string;
	ticker: string | null;
	/** Institution text: plain text only. */
	name: string | null;
	type: string;
	quantity: number;
	value_cents: number;
	pct: number | null;
	cost_basis_cents: number | null;
	gain_cents: number | null;
	gain_pct: number | null;
}

/** `/api/investments`: the same figures as Claude's get_holdings. */
export interface Investments extends Meta {
	total_value_cents: number;
	cost_basis_cents: number;
	gain_cents: number;
	gain_pct: number | null;
	value_without_cost_basis_cents: number;
	allocation: { type: string; value_cents: number; pct: number | null }[];
	holdings_accounts: {
		account_id: number;
		account: string;
		holdings_value_cents: number;
		reported_balance_cents: number | null;
		holdings_date: string;
	}[];
	accounts: {
		account_id: number;
		item_id: number;
		account: string;
		mask: string | null;
		institution: string;
		subtype: string | null;
		balance_cents: number | null;
		balance_date: string | null;
	}[];
	positions: Position[];
	positions_total: number;
	activity: {
		start: string;
		end: string;
		money_added_cents: number;
		money_withdrawn_cents: number;
		dividends_interest_cents: number;
		bought_cents: number;
		sold_cents: number;
		fees_cents: number;
		transactions: number;
	};
}

/** One dated item in the forecast: a bill, card payment, income or planned expense. */
export interface ForecastEvent {
	date: string;
	what: string;
	/** Plaid's sign: positive = money out, negative = money in. */
	amount_cents: number;
	source: string;
	account: string | null;
	/** Third-party text: plain text only. */
	payee: string | null;
	note: string | null;
}

export interface CashPoint {
	date: string;
	cash_cents: number;
}

export interface PurchaseCheck {
	amount_cents: number;
	date: string;
	lowest: CashPoint;
	stays_above_floor: boolean;
	room_above_floor_cents: number;
	most_that_day_cents: number;
}

/** Same figures as Claude's forecast_cash, in cents. */
export interface Forecast extends Meta {
	start: string;
	end: string;
	cash_now_cents: number;
	cash_accounts: { account: string; cash_cents: number; balance_date: string }[];
	everyday_spending: { per_day_cents: number; based_on_days: number };
	safety_floor: { cents: number; source: string };
	events: ForecastEvent[];
	lowest: CashPoint;
	end_cash_cents: number;
	can_spend_today_cents: number;
	daily_cash: CashPoint[];
	not_counted: string[];
	assumptions: string[];
	purchase: PurchaseCheck | null;
}

export interface UpcomingItem {
	obligation_id: number;
	date: string;
	kind: 'card_statement' | 'rent' | 'tuition' | 'bill' | 'income';
	type: string;
	label: string | null;
	/** Third-party text: plain text only. */
	payee: string | null;
	/** Plaid's sign: positive = money out, negative = money in. */
	amount_cents: number;
	amount_basis: string;
	estimated: boolean;
	repeats: string;
	account: string | null;
	paid_from: string | null;
	late: boolean;
}

export interface HowToFix {
	claude: string;
	command: string;
}

/** Same figures as Claude's upcoming_obligations, in cents. */
export interface Upcoming extends Meta {
	start: string;
	end: string;
	money_out_cents: number;
	money_in_cents: number;
	net_cents: number;
	next_income: { date: string; amount_cents: number } | null;
	money_out_before_next_income_cents: number;
	items: UpcomingItem[];
	cards_without_a_due_date: ({
		account: string;
		account_id: number;
		owed_cents: number;
	} & HowToFix)[];
	note: string;
	edit: HowToFix;
}

export type ReviewKind = 'one_sided' | 'unconfirmed' | 'possible_pair';

export interface ReviewSide {
	txn_id: number;
	date: string;
	amount_cents: number;
	account: string | null;
	/** Third-party text: plain text only. */
	text: string | null;
}

export interface ReviewItem {
	kind: ReviewKind;
	date: string;
	explanation: string;
	link_id: number | null;
	out: ReviewSide;
	in: ReviewSide | null;
}

export interface TransferReview extends Meta {
	total: number;
	counts: Partial<Record<ReviewKind, number>>;
	items: ReviewItem[];
	rules_pending: boolean;
	undo_command: string;
}

export type TransferAction = 'confirm' | 'not_transfer' | 'pair' | 'undo';

/** The request body for one review decision (pure, so it's tested). */
export function decisionBody(
	item: ReviewItem,
	choice: 'yes' | 'no'
): { action: TransferAction; link_id?: number; txn_ids?: number[] } {
	const ids = item.in ? [item.out.txn_id, item.in.txn_id] : [item.out.txn_id];
	if (choice === 'no') return { action: 'not_transfer', txn_ids: ids };
	if (item.kind === 'possible_pair') return { action: 'pair', txn_ids: ids };
	return { action: 'confirm', link_id: item.link_id ?? undefined };
}
