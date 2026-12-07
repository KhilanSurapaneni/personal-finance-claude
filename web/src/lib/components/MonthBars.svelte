<script lang="ts">
	import type { MonthSpend } from '#lib/api.ts';
	import { categoryStyle } from '#lib/categories.ts';
	import { monthLabel } from '#lib/dates.ts';
	import { formatUsd } from '#lib/money.ts';
	import { privacy } from '#lib/privacy.svelte.ts';

	interface Props {
		months: MonthSpend[];
		selected: string;
		onselect: (month: string) => void;
	}

	let { months, selected, onselect }: Props = $props();
	let top = $derived(Math.max(1, ...months.map((m) => m.total_cents)));

	/** Category segments for one month, sized by their share of it (display only). */
	function segments(m: MonthSpend): { category: string; weight: number }[] {
		const positive = m.categories
			.filter((c) => c.spend_cents > 0)
			.sort((a, b) => b.spend_cents - a.spend_cents);
		const top = positive
			.slice(0, SEGMENTS)
			.map((c) => ({ category: c.category, weight: c.spend_cents }));
		const rest = positive.slice(SEGMENTS).reduce((w, c) => w + c.spend_cents, 0);
		return rest > 0 ? [...top, { category: 'OTHER', weight: rest }] : top;
	}
	const SEGMENTS = 4; // the biggest categories get their colour; the rest share grey
</script>

<div class="bars" role="group" aria-label="Spending per month">
	{#each months as m, i (m.month)}
		{@const isSelected = m.month === selected}
		<button
			type="button"
			class:selected={isSelected}
			class:partial={m.partial}
			aria-pressed={isSelected}
			aria-label="{monthLabel(m.month, true)}{m.partial ? ' so far' : ''}: {privacy.hidden
				? 'amount hidden'
				: formatUsd(m.total_cents, { whole: true })}"
			onclick={() => onselect(m.month)}
		>
			<span class="amount" aria-hidden="true">
				{#if isSelected && !privacy.hidden}{formatUsd(m.total_cents, { whole: true })}{/if}
			</span>
			<span class="track">
				<span
					class="stack"
					style:animation-delay="{i * 45}ms"
					style:height="{Math.max(2, (Math.max(0, m.total_cents) / top) * 100)}%"
				>
					{#each segments(m) as s (s.category)}
						<span style:flex-grow={s.weight} style:background={categoryStyle(s.category).color}
						></span>
					{/each}
				</span>
			</span>
			<span class="label">{monthLabel(m.month)}{m.partial ? '*' : ''}</span>
		</button>
	{/each}
</div>
{#if months.some((m) => m.partial)}
	<p class="foot">* This month so far</p>
{/if}

<style>
	.bars {
		display: grid;
		grid-auto-flow: column;
		grid-auto-columns: minmax(0, 1fr);
		gap: 4px;
		align-items: end;
	}
	button {
		display: grid;
		grid-template-rows: 18px 140px auto;
		gap: 6px;
		justify-items: center;
		padding: 6px 0 8px;
		border: 0;
		border-radius: var(--radius-sm);
		background: none;
		color: var(--muted);
		cursor: pointer;
		transition: background 0.2s var(--ease);
	}
	button.selected {
		background: var(--surface-2);
		color: var(--fg);
	}
	.amount {
		font-size: var(--t-micro);
		font-weight: 600;
		font-variant-numeric: tabular-nums;
		white-space: nowrap;
	}
	.track {
		display: flex;
		align-items: flex-end;
		width: 62%;
		max-width: 34px;
		height: 100%;
	}
	.stack {
		display: flex;
		flex-direction: column-reverse;
		gap: 2px;
		width: 100%;
		min-height: 3px;
		border-radius: 8px 8px 4px 4px;
		overflow: hidden;
		opacity: 0.72;
		transition: opacity 0.25s var(--ease);
	}
	.stack span {
		flex-basis: 0;
		flex-shrink: 1;
		min-height: 0;
	}
	button.selected .stack {
		opacity: 1;
	}
	@media (hover: hover) {
		button:hover .stack {
			opacity: 0.88;
		}
	}
	@media (prefers-reduced-motion: no-preference) {
		.stack {
			transform-origin: bottom;
			animation: rise 0.6s var(--ease) both;
		}
	}
	@keyframes rise {
		from {
			transform: scaleY(0);
		}
	}
	.label {
		font-size: var(--t-micro);
		font-weight: 550;
	}
	.foot {
		margin: 8px 0 0;
		color: var(--muted);
		font-size: var(--t-micro);
	}
</style>
