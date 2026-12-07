/** Display names for Plaid's personal finance category labels (e.g. FOOD_AND_DRINK). */

const SPECIAL: Record<string, string> = {
	UNKNOWN: 'Uncategorized',
	GENERAL_MERCHANDISE: 'Shopping',
	GENERAL_SERVICES: 'Services',
	LOAN_PAYMENTS: 'Loan payments',
	BANK_FEES: 'Bank fees',
	TRANSFER_OUT: 'Money sent',
	TRANSFER_IN: 'Money received'
};

/**
 * One-line explanations for labels that need one. Money sent / received are
 * one-sided transfers (to people, or to accounts that aren't linked), which the
 * ledger counts as spending or income; transfers between linked accounts never
 * show up here.
 */
export const CATEGORY_NOTES: Record<string, string> = {
	TRANSFER_OUT: 'Sent to people or to accounts that aren’t linked, so it counts as spending.',
	TRANSFER_IN: 'Received from people or from accounts that aren’t linked, so it counts as income.'
};

/** "FOOD_AND_DRINK" → "Food and drink". Unknown labels are sentence-cased the same way. */
export function categoryLabel(raw: string): string {
	const special = SPECIAL[raw];
	if (special) return special;
	const words = raw.toLowerCase().split('_').filter(Boolean);
	if (!words.length) return 'Uncategorized';
	const text = words.join(' ');
	return text.charAt(0).toUpperCase() + text.slice(1);
}

const SECURITY_TYPES: Record<string, string> = {
	equity: 'Stocks',
	etf: 'ETFs',
	'mutual fund': 'Mutual funds',
	'fixed income': 'Bonds',
	cash: 'Cash',
	cryptocurrency: 'Crypto',
	derivative: 'Options',
	loan: 'Loans',
	other: 'Other'
};

/** Plaid security type ("mutual fund") → "Mutual funds". */
export function securityTypeLabel(raw: string): string {
	return SECURITY_TYPES[raw.toLowerCase()] ?? categoryLabel(raw.toUpperCase().replace(/ /g, '_'));
}

/** "+12.34%" / "-1.50%" for a percentage number (null → ""). */
export function signedPct(pct: number | null): string {
	if (pct === null) return '';
	return `${pct > 0 ? '+' : ''}${pct.toFixed(2)}%`;
}

const TOPICS: Record<string, string> = {
	income: 'Income',
	fixed_costs: 'Fixed costs',
	goals: 'Goals',
	planned_expenses: 'Planned expenses',
	preferences: 'Preferences'
};

/** Profile fact topic → heading. */
export function topicLabel(topic: string): string {
	return TOPICS[topic] ?? categoryLabel(topic.toUpperCase());
}

/** Plaid account subtype ("credit card") → "Credit card". */
export function subtypeLabel(subtype: string | null, type: string): string {
	const raw = subtype ?? type;
	return raw.charAt(0).toUpperCase() + raw.slice(1);
}
