import { describe, expect, it } from 'vitest';
import { apiResponse, MAX_SAVED, type Deps } from './offline-cache.ts';
import { DATA_CACHE, OFFLINE_HEADER, SAVED_HEADER } from './offline.ts';

/** Just enough of the Cache API (insertion-ordered, keyed by URL). */
class FakeCache {
	entries = new Map<string, Response>();
	async match(req: Request): Promise<Response | undefined> {
		return this.entries.get(req.url)?.clone();
	}
	async put(req: Request, res: Response): Promise<void> {
		this.entries.set(req.url, res);
	}
	async delete(req: Request): Promise<boolean> {
		return this.entries.delete(req.url);
	}
	async keys(): Promise<Request[]> {
		return [...this.entries.keys()].map((u) => new Request(u));
	}
}

class FakeStorage {
	stores = new Map<string, FakeCache>();
	async open(name: string): Promise<FakeCache> {
		if (!this.stores.has(name)) this.stores.set(name, new FakeCache());
		return this.stores.get(name)!;
	}
}

const url = (path: string) => new Request(`http://127.0.0.1:8766${path}`);
const json = (body: unknown, status = 200) =>
	new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

function setup(network: (req: Request) => Promise<Response>) {
	const storage = new FakeStorage();
	const deps: Deps = {
		caches: storage as unknown as CacheStorage,
		fetch: network,
		now: () => new Date('2026-12-06T06:00:00Z')
	};
	return { deps, storage };
}

describe('apiResponse', () => {
	it('returns fresh answers unmarked and saves them', async () => {
		const { deps, storage } = setup(async () => json({ net: 1 }));
		const res = await apiResponse(deps, url('/api/overview'));
		expect(res.headers.get(OFFLINE_HEADER)).toBeNull();
		expect(await res.json()).toEqual({ net: 1 });
		const saved = (await storage.open(DATA_CACHE)).entries.get(url('/api/overview').url);
		expect(saved?.headers.get(SAVED_HEADER)).toBe('2026-12-06T06:00:00.000Z');
	});

	it('serves the saved copy, marked offline, when the Mac is unreachable', async () => {
		let online = true;
		const { deps } = setup(async () => {
			if (!online) throw new TypeError('Failed to fetch');
			return json({ net: 1 });
		});
		await apiResponse(deps, url('/api/overview'));
		online = false;
		const res = await apiResponse(deps, url('/api/overview'));
		expect(res.headers.get(OFFLINE_HEADER)).toBe('2026-12-06T06:00:00.000Z');
		expect(await res.json()).toEqual({ net: 1 });
	});

	it('treats a gateway error (API job stopped) like being offline', async () => {
		let status = 200;
		const { deps } = setup(async () => json({ ok: status === 200 }, status));
		await apiResponse(deps, url('/api/health'));
		status = 502;
		const res = await apiResponse(deps, url('/api/health'));
		expect(res.status).toBe(200);
		expect(res.headers.get(OFFLINE_HEADER)).not.toBeNull();
	});

	it('fails as before when nothing was saved', async () => {
		const { deps } = setup(async () => {
			throw new TypeError('Failed to fetch');
		});
		await expect(apiResponse(deps, url('/api/overview'))).rejects.toThrow('Failed to fetch');
		const gateway = setup(async () => json({}, 502));
		expect((await apiResponse(gateway.deps, url('/api/overview'))).status).toBe(502);
	});

	it('never saves error answers', async () => {
		const { deps, storage } = setup(async () => json({ detail: 'bad' }, 422));
		await apiResponse(deps, url('/api/transactions?limit=0'));
		expect((await storage.open(DATA_CACHE)).entries.size).toBe(0);
	});

	it('keeps each query separately and drops the oldest past the cap', async () => {
		const { deps, storage } = setup(async (req) => json({ url: req.url }));
		for (let i = 0; i < MAX_SAVED + 5; i++)
			await apiResponse(deps, url(`/api/transactions?q=${i}`));
		const keys = [...(await storage.open(DATA_CACHE)).entries.keys()];
		expect(keys).toHaveLength(MAX_SAVED);
		expect(keys[0]).toContain('q=5');
		expect(keys.at(-1)).toContain(`q=${MAX_SAVED + 4}`);
	});
});
