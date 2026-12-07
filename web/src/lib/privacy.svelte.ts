/**
 * "Hide amounts": one switch that masks every dollar figure (CLAUDE.md §13.4),
 * for opening the app around other people or taking screenshots. Remembered
 * on this device only; if storage is unavailable it just starts visible.
 */

const KEY = 'finance.hideAmounts';

function load(): boolean {
	try {
		return globalThis.localStorage?.getItem(KEY) === '1';
	} catch {
		return false;
	}
}

export const privacy = $state({ hidden: load() });

export function toggleHidden(): void {
	privacy.hidden = !privacy.hidden;
	try {
		globalThis.localStorage?.setItem(KEY, privacy.hidden ? '1' : '0');
	} catch {
		// Private browsing or blocked storage: the switch still works for this visit.
	}
}
