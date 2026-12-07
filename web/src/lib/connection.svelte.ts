/**
 * Whether the screen is showing saved (offline) data, and a refresh signal.
 *
 * `offlineSavedAt` is set whenever the API answer came from the service
 * worker's saved copy and cleared on any fresh answer; the layout shows the
 * "Offline" banner whenever it is set (CLAUDE.md §13.3: never show saved data
 * without it). Screens read `connection.tick` in their load effects, so
 * `reload()` (pull-to-refresh, the refresh button, returning to the app)
 * fetches everything again. No polling.
 */

export const connection = $state<{ offlineSavedAt: string | null; tick: number }>({
	offlineSavedAt: null,
	tick: 0
});

export function markResponse(savedAt: string | null): void {
	connection.offlineSavedAt = savedAt;
}

export function reload(): void {
	connection.tick += 1;
}
