/**
 * The service worker's API caching, as plain functions so they can be tested
 * without a browser (CLAUDE.md §13.3). Network first; every good answer is
 * saved; when the Mac can't be reached the saved copy is returned, marked with
 * `OFFLINE_HEADER` so the page always shows the "Offline" banner with it.
 */

import { DATA_CACHE, OFFLINE_HEADER, SAVED_HEADER } from './offline.ts';

export const MAX_SAVED = 80; // API responses kept (oldest dropped first)
/** tailscale serve is up but the API job isn't: treat like the Mac being away. */
export const UNREACHABLE = new Set([502, 503, 504]);

export interface Deps {
	caches: CacheStorage;
	fetch: (request: Request) => Promise<Response>;
	now?: () => Date;
}

export async function save(deps: Deps, request: Request, response: Response): Promise<void> {
	const headers = new Headers(response.headers);
	headers.set(SAVED_HEADER, (deps.now ?? (() => new Date()))().toISOString());
	const copy = new Response(await response.clone().blob(), {
		status: response.status,
		statusText: response.statusText,
		headers
	});
	const cache = await deps.caches.open(DATA_CACHE);
	await cache.delete(request); // re-insert so it counts as newest
	await cache.put(request, copy);
	const keys = await cache.keys();
	await Promise.all(
		keys.slice(0, Math.max(0, keys.length - MAX_SAVED)).map((k) => cache.delete(k))
	);
}

export async function offlineCopy(deps: Deps, request: Request): Promise<Response | undefined> {
	const cache = await deps.caches.open(DATA_CACHE);
	const saved = await cache.match(request);
	if (!saved) return undefined;
	const headers = new Headers(saved.headers);
	headers.set(OFFLINE_HEADER, saved.headers.get(SAVED_HEADER) ?? 'unknown');
	return new Response(saved.body, { status: saved.status, headers });
}

/** Answer an `/api/*` GET: fresh when possible, the saved copy when the Mac is away. */
export async function apiResponse(deps: Deps, request: Request): Promise<Response> {
	let response: Response;
	try {
		response = await deps.fetch(request);
	} catch (error) {
		const saved = await offlineCopy(deps, request);
		if (saved) return saved;
		throw error;
	}
	if (UNREACHABLE.has(response.status)) return (await offlineCopy(deps, request)) ?? response;
	if (response.ok) await save(deps, request, response);
	return response;
}
