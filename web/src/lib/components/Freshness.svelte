<script lang="ts">
	import type { Meta } from '#lib/api.ts';
	import { dateTime as when, longDate } from '#lib/dates.ts';
	import Icon from './Icon.svelte';

	/**
	 * When the data is from, plus data-quality notes. Notes fold into one line
	 * that opens on tap, except where `open` asks for them in full (Accounts).
	 */
	let { meta, open = false }: { meta: Meta; open?: boolean } = $props();
	let count = $derived(meta.data_quality.length);
	/** Notes come from the API with ISO dates; show them the way the rest of the app does. */
	const readable = (note: string) => note.replace(/\b\d{4}-\d{2}-\d{2}\b/g, (d) => longDate(d));
</script>

<div class="freshness">
	<p class="as-of">
		<Icon name="clock" size={14} />
		{meta.as_of ? `Updated ${when(meta.as_of)}` : 'Not every bank has synced yet'}
	</p>
	{#if count}
		<details {open}>
			<summary>
				<Icon name="info" size={14} />
				{count === 1 ? '1 data note' : `${count} data notes`}
				<span class="chev"><Icon name="chevronDown" size={14} /></span>
			</summary>
			<ul aria-label="Data quality notes">
				{#each meta.data_quality as note (note)}
					<li>{readable(note)}</li>
				{/each}
			</ul>
		</details>
	{/if}
</div>

<style>
	.freshness {
		display: flex;
		flex-wrap: wrap;
		align-items: flex-start;
		gap: 6px 14px;
		color: var(--muted);
		font-size: var(--t-small);
	}
	.as-of,
	summary {
		display: inline-flex;
		align-items: center;
		gap: 5px;
		min-height: 28px;
		margin: 0;
	}
	details {
		flex: 1 1 auto;
	}
	summary {
		list-style: none;
		padding: 0 10px;
		border-radius: 999px;
		background: var(--notice-soft);
		color: var(--notice);
		font-weight: 550;
		cursor: pointer;
	}
	summary::-webkit-details-marker {
		display: none;
	}
	.chev {
		display: inline-flex;
		transition: transform 0.2s var(--ease);
	}
	details[open] .chev {
		transform: rotate(180deg);
	}
	ul {
		margin: 8px 0 0;
		padding: 12px 14px 12px 30px;
		border-radius: var(--radius-sm);
		background: var(--notice-soft);
		color: var(--notice);
		line-height: 1.5;
	}
	li + li {
		margin-top: 6px;
	}
</style>
