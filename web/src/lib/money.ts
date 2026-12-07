/**
 * Money display. The API sends integer cents with Plaid's sign
 * (positive = money out of the account, negative = money in), exactly as the
 * ledger stores it (CLAUDE.md §5). Conversion to dollars happens only here,
 * for display; nothing in the UI does arithmetic on dollar floats.
 */

const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' });
const usdWhole = new Intl.NumberFormat('en-US', {
	style: 'currency',
	currency: 'USD',
	maximumFractionDigits: 0
});

export const HIDDEN = '$•••••';

/** "$1,234.56" (or "-$1,234.56"). `whole` drops the cents for big headline numbers. */
export function formatUsd(cents: number, { whole = false }: { whole?: boolean } = {}): string {
	if (!Number.isSafeInteger(cents)) throw new TypeError(`not a whole number of cents: ${cents}`);
	return (whole ? usdWhole : usd).format(cents / 100);
}

export type Direction = 'in' | 'out';

/** A ledger amount as a direction plus an unsigned display amount ("out", "$12.34"). */
export function flow(cents: number): { direction: Direction; text: string } {
	return { direction: cents < 0 ? 'in' : 'out', text: formatUsd(Math.abs(cents)) };
}

/** "12.3%" from a part and a whole (null when the whole is 0). */
export function formatPct(part: number, whole: number, digits = 1): string | null {
	if (whole === 0) return null;
	return `${((100 * part) / whole).toFixed(digits)}%`;
}

/**
 * A dollar amount typed by the owner ("12", "12.5", "$1,200.00") as integer
 * cents. Empty text is `null` (no filter); anything else unparseable is `NaN`.
 */
export function parseDollars(text: string): number | null {
	const t = text.trim().replace(/^\$/, '').replace(/,/g, '');
	if (t === '') return null;
	const m = /^(\d+)(?:\.(\d{0,2}))?$/.exec(t);
	if (!m) return NaN;
	return Number(m[1]) * 100 + Number((m[2] ?? '').padEnd(2, '0'));
}

/** Free text with every "$1,234.56"-style amount replaced, for the hide-amounts toggle. */
export function maskDollars(text: string): string {
	return text.replace(/-?\$\s?\d[\d,]*(\.\d+)?(\s?[kKmM]\b)?/g, HIDDEN);
}
