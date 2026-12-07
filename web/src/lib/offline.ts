/**
 * Shared between the service worker and the page: where saved API responses
 * live and the headers that mark a response as served from that store.
 */

export const DATA_CACHE = 'finance-data';
/** When a response was saved (set on every stored copy). */
export const SAVED_HEADER = 'X-Saved-At';
/** Present only on a saved copy served because the Mac couldn't be reached. */
export const OFFLINE_HEADER = 'X-Offline-Saved-At';

/** Delete every saved API response from this browser. Returns whether anything was removed. */
export async function clearSavedData(): Promise<boolean> {
	if (typeof caches === 'undefined') return false;
	return caches.delete(DATA_CACHE);
}

/** How many API responses are saved for offline use. */
export async function savedCount(): Promise<number> {
	if (typeof caches === 'undefined' || !(await caches.has(DATA_CACHE))) return 0;
	return (await (await caches.open(DATA_CACHE)).keys()).length;
}
