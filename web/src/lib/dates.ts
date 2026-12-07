/** Date display. The API sends plain ISO dates (YYYY-MM-DD) in the owner's time zone. */

function local(iso: string): Date {
	return new Date(`${iso.slice(0, 10)}T12:00:00`); // noon: no time-zone edge shifts the day
}

/** "Nov 5, 2026" */
export function longDate(iso: string): string {
	return local(iso).toLocaleDateString('en-US', {
		month: 'short',
		day: 'numeric',
		year: 'numeric'
	});
}

/** "Nov 5" */
export function shortDate(iso: string): string {
	return local(iso).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

/** "2026-11" → "Nov" (or "November" when `long`). */
export function monthLabel(month: string, long = false): string {
	return local(`${month}-01`).toLocaleDateString('en-US', { month: long ? 'long' : 'short' });
}

/** ISO date `days` before `iso`. */
export function daysBefore(iso: string, days: number): string {
	const d = local(iso);
	d.setDate(d.getDate() - days);
	const pad = (n: number) => String(n).padStart(2, '0');
	return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** "Dec 5, 10:19 PM" from an ISO timestamp. */
export function dateTime(iso: string): string {
	return new Date(iso).toLocaleString('en-US', {
		month: 'short',
		day: 'numeric',
		hour: 'numeric',
		minute: '2-digit'
	});
}

/** Today's ISO date in the device's zone. */
export function todayIso(): string {
	return new Date().toLocaleDateString('en-CA');
}

/** Day group heading: "Today", "Yesterday", "Thu, Dec 4", or "Thu, Dec 4, 2025" in another year. */
export function dayHeading(iso: string, today: string = todayIso()): string {
	if (iso === today) return 'Today';
	if (iso === daysBefore(today, 1)) return 'Yesterday';
	const d = local(iso);
	const sameYear = iso.slice(0, 4) === today.slice(0, 4);
	return d.toLocaleDateString('en-US', {
		weekday: 'short',
		month: 'short',
		day: 'numeric',
		...(sameYear ? {} : { year: 'numeric' })
	});
}
