<script lang="ts">
	import { flow, formatUsd, HIDDEN } from '#lib/money.ts';
	import { privacy } from '#lib/privacy.svelte.ts';

	interface Props {
		/** Integer cents with the ledger's sign. */
		cents: number;
		/** Show as "in"/"out" with an unsigned amount instead of a signed one. */
		asFlow?: boolean;
		whole?: boolean;
	}

	let { cents, asFlow = false, whole = false }: Props = $props();
	let shown = $derived(asFlow ? flow(cents) : null);
</script>

<!--
	Hidden amounts keep their direction: money in still reads "+" in green, so
	hiding figures in public doesn't hide what happened.
-->
{#if privacy.hidden}
	{#if shown?.direction === 'in'}
		<span class="money hidden in" aria-label="money in, amount hidden">+{HIDDEN}</span>
	{:else}
		<span class="money hidden" aria-label="amount hidden">{HIDDEN}</span>
	{/if}
{:else if shown}
	<span class="money {shown.direction}">{shown.direction === 'in' ? '+' : ''}{shown.text}</span>
{:else}
	<span class="money">{formatUsd(cents, { whole })}</span>
{/if}

<style>
	.money {
		font-variant-numeric: tabular-nums;
		white-space: nowrap;
	}
	.in {
		color: var(--positive);
	}
	.hidden {
		letter-spacing: 0.04em;
	}
	.hidden:not(.in) {
		color: var(--muted);
	}
</style>
