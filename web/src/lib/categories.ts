/**
 * Colour and icon for each Plaid personal finance category (primary label).
 * Colour means category everywhere it appears: bars, row tiles, month stacks.
 */
import type { IconName } from './components/Icon.svelte';

export interface CategoryStyle {
	/** CSS custom property holding the colour, e.g. "var(--cat-food)". */
	color: string;
	icon: IconName;
}

const STYLES: Record<string, CategoryStyle> = {
	FOOD_AND_DRINK: { color: 'var(--cat-food)', icon: 'food' },
	GENERAL_MERCHANDISE: { color: 'var(--cat-shopping)', icon: 'bag' },
	TRANSPORTATION: { color: 'var(--cat-transport)', icon: 'car' },
	TRAVEL: { color: 'var(--cat-travel)', icon: 'plane' },
	RENT_AND_UTILITIES: { color: 'var(--cat-home)', icon: 'house' },
	HOME_IMPROVEMENT: { color: 'var(--cat-utilities)', icon: 'bolt' },
	ENTERTAINMENT: { color: 'var(--cat-fun)', icon: 'ticket' },
	MEDICAL: { color: 'var(--cat-health)', icon: 'heart' },
	PERSONAL_CARE: { color: 'var(--cat-care)', icon: 'care' },
	GENERAL_SERVICES: { color: 'var(--cat-services)', icon: 'wrench' },
	LOAN_PAYMENTS: { color: 'var(--cat-loans)', icon: 'loan' },
	BANK_FEES: { color: 'var(--cat-fees)', icon: 'receipt' },
	GOVERNMENT_AND_NON_PROFIT: { color: 'var(--cat-gov)', icon: 'landmark' },
	TRANSFER_OUT: { color: 'var(--cat-sent)', icon: 'sendOut' },
	TRANSFER_IN: { color: 'var(--cat-received)', icon: 'receiveIn' },
	INCOME: { color: 'var(--cat-received)', icon: 'wallet' }
};

const OTHER: CategoryStyle = { color: 'var(--cat-other)', icon: 'dots' };

export function categoryStyle(raw: string): CategoryStyle {
	return STYLES[raw] ?? OTHER;
}
