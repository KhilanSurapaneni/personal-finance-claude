import { describe, expect, it } from 'vitest';
import { categoryLabel, securityTypeLabel, signedPct, subtypeLabel, topicLabel } from './labels.ts';

describe('categoryLabel', () => {
	it('sentence-cases Plaid labels', () => {
		expect(categoryLabel('FOOD_AND_DRINK')).toBe('Food and drink');
		expect(categoryLabel('RENT_AND_UTILITIES')).toBe('Rent and utilities');
		expect(categoryLabel('TRAVEL')).toBe('Travel');
	});
	it('uses friendlier names for a few', () => {
		expect(categoryLabel('GENERAL_MERCHANDISE')).toBe('Shopping');
		expect(categoryLabel('UNKNOWN')).toBe('Uncategorized');
		expect(categoryLabel('')).toBe('Uncategorized');
	});
});

describe('securityTypeLabel and signedPct', () => {
	it('names security types', () => {
		expect(securityTypeLabel('mutual fund')).toBe('Mutual funds');
		expect(securityTypeLabel('etf')).toBe('ETFs');
		expect(securityTypeLabel('unit trust')).toBe('Unit trust');
	});
	it('signs percentages', () => {
		expect(signedPct(12.345)).toBe('+12.35%');
		expect(signedPct(-1.5)).toBe('-1.50%');
		expect(signedPct(0)).toBe('0.00%');
		expect(signedPct(null)).toBe('');
	});
});

describe('topic and subtype labels', () => {
	it('names fact topics and account subtypes', () => {
		expect(topicLabel('planned_expenses')).toBe('Planned expenses');
		expect(topicLabel('new_topic')).toBe('New topic');
		expect(subtypeLabel('credit card', 'credit')).toBe('Credit card');
		expect(subtypeLabel(null, 'investment')).toBe('Investment');
	});
});
