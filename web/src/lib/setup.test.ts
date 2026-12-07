import { describe, expect, it } from 'vitest';
import { screenNote, stageCopy } from './setup.ts';

describe('setup copy', () => {
	it('has words for every stage before ready', () => {
		for (const stage of ['keys', 'link', 'first_sync'] as const) {
			const { title, summary } = stageCopy(stage);
			expect(title.length).toBeGreaterThan(0);
			expect(summary).not.toMatch(/\$0/);
		}
		expect(stageCopy('first_sync').summary).toContain('30 minutes');
	});

	it('says what each screen will show', () => {
		expect(screenNote('/')).toContain('net worth');
		expect(screenNote('/spending')).toContain('Spending');
		expect(screenNote('/plan/forecast')).toContain('forecast');
		expect(screenNote('/investments')).toContain('brokerage');
		expect(screenNote('/accounts')).toContain('connection status');
	});
});
