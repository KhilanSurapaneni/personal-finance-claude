import { describe, expect, it } from 'vitest';
import { ApiError, decisionBody, postAction, withQuery, type ReviewItem } from './api.ts';

describe('withQuery', () => {
	it('encodes values and skips empty ones', () => {
		expect(
			withQuery('/api/transactions', {
				q: 'café & co',
				account_id: 3,
				spend_only: true,
				category: '',
				min_cents: null,
				max_cents: undefined,
				other: false
			})
		).toBe('/api/transactions?q=caf%C3%A9+%26+co&account_id=3&spend_only=true');
		expect(withQuery('/api/recurring', {})).toBe('/api/recurring');
	});
});

describe('postAction', () => {
	it('sends JSON with the action header and returns the answer', async () => {
		let seen: RequestInit | undefined;
		const fetcher = (async (_path: string, init?: RequestInit) => {
			seen = init;
			return new Response(JSON.stringify({ id: 4, status: 'active' }), { status: 200 });
		}) as typeof fetch;
		const answer = await postAction('/api/facts/4/approve', {}, fetcher);
		expect(answer).toEqual({ id: 4, status: 'active' });
		expect(seen?.method).toBe('POST');
		expect((seen?.headers as Record<string, string>)['X-Finance-Action']).toBe('1');
		expect((seen?.headers as Record<string, string>)['Content-Type']).toBe('application/json');
	});

	it("explains a refusal and a Mac that can't be reached", async () => {
		const refused = (async () =>
			new Response(JSON.stringify({ detail: 'fact 4 is already rejected' }), {
				status: 422
			})) as typeof fetch;
		await expect(postAction('/api/facts/4/reject', {}, refused)).rejects.toThrow(
			'Not changed: fact 4 is already rejected.'
		);
		const offline = (async () => {
			throw new TypeError('network');
		}) as typeof fetch;
		await expect(postAction('/api/facts/4/reject', {}, offline)).rejects.toBeInstanceOf(ApiError);
	});
});

describe('decisionBody', () => {
	const side = (txn_id: number, amount_cents: number) => ({
		txn_id,
		date: '2026-12-01',
		amount_cents,
		account: null,
		text: null
	});
	const pair: ReviewItem = {
		kind: 'possible_pair',
		date: '2026-12-02',
		explanation: '',
		link_id: null,
		out: side(1, 4000),
		in: side(2, -4000)
	};
	const oneSided: ReviewItem = { ...pair, kind: 'one_sided', link_id: 7, in: null };

	it('pairs a look-alike or confirms a link', () => {
		expect(decisionBody(pair, 'yes')).toEqual({ action: 'pair', txn_ids: [1, 2] });
		expect(decisionBody(oneSided, 'yes')).toEqual({ action: 'confirm', link_id: 7 });
	});

	it('marks every side as not a transfer', () => {
		expect(decisionBody(pair, 'no')).toEqual({ action: 'not_transfer', txn_ids: [1, 2] });
		expect(decisionBody(oneSided, 'no')).toEqual({ action: 'not_transfer', txn_ids: [1] });
	});
});
