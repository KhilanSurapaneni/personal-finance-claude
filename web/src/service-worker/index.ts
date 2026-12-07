/**
 * Offline support (CLAUDE.md §13.3).
 *
 * - App shell (built JS/CSS, icons, the page): cached at install, so the app
 *   opens with no connection.
 * - API data: network first. Each successful response is saved; when the Mac
 *   can't be reached (asleep, off the tailnet, the API job stopped) the last
 *   saved copy is served instead, marked with `X-Offline-Saved-At` so the page
 *   always shows the "Offline" banner with it. Saved data lives only in this
 *   browser and Settings → "Clear cached data" removes it.
 */

import { version } from '$app/env';
import { assets, immutable } from '$app/manifest';
import { self as sw } from '$app/service-worker';
import { apiResponse, UNREACHABLE } from '#lib/offline-cache.ts';
import { DATA_CACHE } from '#lib/offline.ts';

const SHELL_CACHE = `shell-${version}`;
// Manifest paths are relative to the site root ("favicon.svg"); requests are absolute.
const absolute = (path: string) => (path.startsWith('/') ? path : `/${path}`);
const SHELL = [...immutable, ...assets].map((f) => absolute(f.path)).concat('/');
const SHELL_SET = new Set(SHELL);
const deps = { caches, fetch: (request: Request) => fetch(request) };

async function shell(request: Request, path: string): Promise<Response> {
	const cache = await caches.open(SHELL_CACHE);
	const hit = await cache.match(path);
	return hit ?? fetch(request);
}

async function page(request: Request): Promise<Response> {
	try {
		const response = await fetch(request);
		if (!UNREACHABLE.has(response.status)) return response;
	} catch {
		// fall through to the cached page
	}
	const cached = await caches.match('/', { cacheName: SHELL_CACHE });
	return cached ?? Response.error();
}

sw.addEventListener('install', (event) => {
	event.waitUntil(
		caches
			.open(SHELL_CACHE)
			.then((cache) => cache.addAll(SHELL))
			.then(() => sw.skipWaiting())
	);
});

// A new build replaces the old shell; saved API data is kept (only Settings clears it).
sw.addEventListener('activate', (event) => {
	event.waitUntil(
		caches
			.keys()
			.then((keys) =>
				Promise.all(
					keys
						.filter((key) => key !== SHELL_CACHE && key !== DATA_CACHE)
						.map((key) => caches.delete(key))
				)
			)
			.then(() => sw.clients.claim())
	);
});

sw.addEventListener('fetch', (event) => {
	const request = event.request;
	if (request.method !== 'GET') return;
	const url = new URL(request.url);
	if (url.origin !== sw.location.origin) return;
	if (url.pathname.startsWith('/api/')) event.respondWith(apiResponse(deps, request));
	else if (SHELL_SET.has(url.pathname) && url.pathname !== '/')
		event.respondWith(shell(request, url.pathname));
	else if (request.mode === 'navigate') event.respondWith(page(request));
});
