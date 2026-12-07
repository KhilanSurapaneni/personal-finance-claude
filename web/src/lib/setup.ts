/** Words for the first-run screens (shown until the first sync). */

import type { Setup } from './api.ts';

/** The headline and one-line summary for where setup stands. */
export function stageCopy(stage: Setup['stage']): { title: string; summary: string } {
	switch (stage) {
		case 'keys':
			return {
				title: "Let's set up your dashboard",
				summary:
					'Nothing is connected yet. Four steps and your accounts show up here; start with your Plaid keys.'
			};
		case 'link':
			return {
				title: 'Link your first bank',
				summary: 'Your Plaid keys are stored. Connect a bank, card or brokerage account next.'
			};
		case 'first_sync':
			return {
				title: 'Waiting for the first sync',
				summary:
					'Your bank is linked. Balances and transactions appear after the first sync, which runs every 30 minutes.'
			};
		default:
			return { title: 'All set', summary: 'Your accounts are synced.' };
	}
}

/** What this screen will show once there is data, by path. */
export function screenNote(path: string): string {
	if (path.startsWith('/spending'))
		return 'Spending by month and category, your transactions and recurring charges will appear here.';
	if (path.startsWith('/plan'))
		return 'Your cash forecast, upcoming bills and income, and transfers to review will appear here.';
	if (path.startsWith('/investments'))
		return 'Holdings appear here once a brokerage account is linked and synced.';
	if (path.startsWith('/accounts'))
		return 'Each linked account, its balance and its connection status will appear here.';
	return "Your net worth, balances and this month's spending will appear here.";
}
