import { describe, expect, it } from 'vitest';
import { dayHeading, daysBefore, longDate, monthLabel, shortDate } from './dates.ts';

describe('dates', () => {
	it('formats ISO dates without shifting the day', () => {
		expect(longDate('2026-11-05')).toBe('Nov 5, 2026');
		expect(shortDate('2026-01-01')).toBe('Jan 1');
		expect(monthLabel('2026-11')).toBe('Nov');
		expect(monthLabel('2026-11', true)).toBe('November');
	});
	it('counts back across months and years', () => {
		expect(daysBefore('2026-03-01', 1)).toBe('2026-02-28');
		expect(daysBefore('2026-01-10', 29)).toBe('2025-12-12');
	});
});

describe('dayHeading', () => {
	it('names today and yesterday, then the weekday and date', () => {
		expect(dayHeading('2026-12-06', '2026-12-06')).toBe('Today');
		expect(dayHeading('2026-12-05', '2026-12-06')).toBe('Yesterday');
		expect(dayHeading('2026-12-03', '2026-12-06')).toBe('Thu, Dec 3');
		expect(dayHeading('2025-12-03', '2026-12-06')).toBe('Wed, Dec 3, 2025');
	});
});
