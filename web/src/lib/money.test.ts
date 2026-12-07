import { describe, expect, it } from 'vitest';
import { flow, formatPct, formatUsd, HIDDEN, maskDollars, parseDollars } from './money.ts';

describe('formatUsd', () => {
	it('formats cents as dollars', () => {
		expect(formatUsd(123456)).toBe('$1,234.56');
		expect(formatUsd(-5)).toBe('-$0.05');
		expect(formatUsd(0)).toBe('$0.00');
	});
	it('can drop cents for headline numbers', () => {
		expect(formatUsd(2_493_078, { whole: true })).toBe('$24,931');
	});
	it('refuses non-integer cents (no float money)', () => {
		expect(() => formatUsd(12.5)).toThrow(TypeError);
		expect(() => formatUsd(Number.NaN)).toThrow(TypeError);
	});
});

describe('flow', () => {
	it('follows the Plaid sign: positive is money out', () => {
		expect(flow(1234)).toEqual({ direction: 'out', text: '$12.34' });
		expect(flow(-300_000)).toEqual({ direction: 'in', text: '$3,000.00' });
	});
});

describe('formatPct', () => {
	it('rounds and guards against a zero whole', () => {
		expect(formatPct(375, 540)).toBe('69.4%');
		expect(formatPct(1, 0)).toBeNull();
	});
});

describe('parseDollars', () => {
	it('turns typed dollars into integer cents', () => {
		expect(parseDollars('12')).toBe(1200);
		expect(parseDollars('12.5')).toBe(1250);
		expect(parseDollars(' $1,200.07 ')).toBe(120007);
		expect(parseDollars('0.99')).toBe(99);
	});
	it('treats empty as no filter and rejects the rest', () => {
		expect(parseDollars('')).toBeNull();
		expect(parseDollars('abc')).toBeNaN();
		expect(parseDollars('-5')).toBeNaN();
		expect(parseDollars('1.234')).toBeNaN();
	});
});

describe('maskDollars', () => {
	it('hides amounts inside text', () => {
		expect(maskDollars('Keep at least $2,000 in checking.')).toBe(
			`Keep at least ${HIDDEN} in checking.`
		);
		expect(maskDollars('Rent is $1,850.50, bonus $5k')).toBe(`Rent is ${HIDDEN}, bonus ${HIDDEN}`);
		expect(maskDollars('No money here')).toBe('No money here');
	});
});
