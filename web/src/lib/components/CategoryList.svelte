<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { CategorySpend } from '#lib/api.ts';
	import { categoryStyle } from '#lib/categories.ts';
	import { CATEGORY_NOTES, categoryLabel } from '#lib/labels.ts';
	import CategoryTile from './CategoryTile.svelte';
	import Icon from './Icon.svelte';
	import Money from './Money.svelte';

	interface Props {
		categories: CategorySpend[];
		/** When set, each row is a button that opens that category. */
		onselect?: (category: string) => void;
		selected?: string | null;
		/** Show only the first N rows (the rest are summed by the caller's link). */
		limit?: number;
		/** Rendered under the selected row (the drill-down), so it opens where the tap was. */
		expanded?: Snippet<[string]>;
	}

	let { categories, onselect, selected = null, limit, expanded }: Props = $props();
	let rows = $derived(limit ? categories.slice(0, limit) : categories);
	let topShare = $derived(Math.max(1, ...categories.map((c) => c.share_pct ?? 0)));
	const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;
</script>

<ul class="cats">
	{#each rows as c (c.category)}
		<li>
			<svelte:element
				this={onselect ? 'button' : 'div'}
				class="item"
				class:selected={selected === c.category}
				type={onselect ? 'button' : undefined}
				aria-pressed={onselect ? selected === c.category : undefined}
				aria-expanded={onselect ? selected === c.category : undefined}
				onclick={onselect ? () => onselect(c.category) : undefined}
				role={onselect ? undefined : 'group'}
				title={CATEGORY_NOTES[c.category]}
			>
				<CategoryTile category={c.category} size={36} />
				<div class="body">
					<div class="row">
						<span class="name">{categoryLabel(c.category)}</span>
						<span class="amount"><Money cents={c.spend_cents} /></span>
					</div>
					<div class="bar" aria-hidden="true">
						<span
							style:width="{Math.max(2, ((c.share_pct ?? 0) / topShare) * 100)}%"
							style:background={categoryStyle(c.category).color}
						></span>
					</div>
					<div class="sub">
						<span>{c.share_pct != null ? `${c.share_pct}%` : ''}</span>
						<span>
							{plural(c.transactions, 'transaction')}{c.refunds
								? ` · ${plural(c.refunds, 'refund')}`
								: ''}
						</span>
					</div>
				</div>
				{#if onselect}
					<span class="chev"><Icon name="chevronDown" size={18} /></span>
				{/if}
			</svelte:element>
			{#if expanded && selected === c.category}
				<div class="expanded">{@render expanded(c.category)}</div>
			{/if}
		</li>
	{/each}
</ul>

<style>
	.cats {
		list-style: none;
		margin: 0;
		padding: 0;
		display: grid;
	}
	.item {
		display: grid;
		grid-template-columns: auto minmax(0, 1fr) auto;
		align-items: center;
		gap: 12px;
		width: 100%;
		padding: 10px 8px;
		border: 0;
		border-radius: var(--radius-sm);
		background: none;
		text-align: left;
	}
	button.item {
		cursor: pointer;
		transition: background 0.2s var(--ease);
	}
	@media (hover: hover) {
		button.item:hover {
			background: var(--surface-2);
		}
	}
	.item.selected {
		background: var(--surface-2);
	}
	.body {
		min-width: 0;
	}
	.row {
		display: flex;
		justify-content: space-between;
		gap: 12px;
	}
	.name {
		overflow: hidden;
		font-weight: 550;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.amount {
		font-weight: 600;
	}
	.bar {
		height: 6px;
		margin-top: 7px;
		border-radius: 999px;
		background: var(--surface-2);
		overflow: hidden;
	}
	.bar span {
		display: block;
		height: 100%;
		border-radius: inherit;
		transform-origin: left;
	}
	@media (prefers-reduced-motion: no-preference) {
		.bar span {
			animation: grow 0.6s var(--ease) both;
		}
	}
	@keyframes grow {
		from {
			transform: scaleX(0);
		}
	}
	.sub {
		display: flex;
		justify-content: space-between;
		gap: 8px;
		margin-top: 5px;
		color: var(--muted);
		font-size: var(--t-micro);
	}
	.expanded {
		padding: 4px 8px 12px 56px;
	}
	@media (prefers-reduced-motion: no-preference) {
		.expanded {
			animation: enter 0.3s var(--ease) both;
		}
	}
	@media (max-width: 480px) {
		.expanded {
			padding-left: 8px;
		}
	}
	.chev {
		color: var(--muted);
		transition: transform 0.25s var(--ease);
	}
	.selected .chev {
		transform: rotate(180deg);
		color: var(--fg);
	}
</style>
