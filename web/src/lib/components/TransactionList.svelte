<script lang="ts">
	import type { Transaction } from '#lib/api.ts';
	import { dayHeading, todayIso } from '#lib/dates.ts';
	import { categoryLabel } from '#lib/labels.ts';
	import CategoryTile from './CategoryTile.svelte';
	import Icon from './Icon.svelte';
	import Money from './Money.svelte';

	interface Props {
		transactions: Transaction[];
		empty?: string;
	}
	let { transactions, empty = 'No transactions match.' }: Props = $props();

	/** Consecutive rows grouped by date (the API sends newest first). */
	let days = $derived.by(() => {
		const today = todayIso();
		const groups: { date: string; heading: string; rows: Transaction[] }[] = [];
		for (const t of transactions) {
			const last = groups[groups.length - 1];
			if (last && last.date === t.date) last.rows.push(t);
			else groups.push({ date: t.date, heading: dayHeading(t.date, today), rows: [t] });
		}
		return groups;
	});
</script>

{#if transactions.length === 0}
	<p class="empty">{empty}</p>
{:else}
	<div class="days">
		{#each days as day (day.date)}
			<section class="day" aria-label={day.heading}>
				<h3 class="heading">{day.heading}</h3>
				<ul>
					{#each day.rows as t (t.id)}
						<li>
							<CategoryTile category={t.category} />
							<div class="text">
								<!-- Third-party text: plain text only, never {@html}. -->
								<span class="who">{t.merchant ?? t.description ?? 'Unknown'}</span>
								<span class="sub">
									<span class="cat">{categoryLabel(t.category)}</span>
									<span class="acct">{t.account}</span>
								</span>
							</div>
							<div class="right">
								<span class="amount" class:pending={t.pending}>
									<Money cents={t.amount_cents} asFlow />
								</span>
								{#if t.pending}
									<span class="tag neutral"><Icon name="clock" size={12} />Pending</span>
								{:else if t.possible_reimbursement}
									<span
										class="tag notice"
										title="Money in on a payment app; maybe someone paying you back"
									>
										Paid back?
									</span>
								{:else if t.kind === 'refund'}
									<span class="tag neutral">Refund</span>
								{:else if t.kind === 'income'}
									<span class="tag positive">Income</span>
								{:else if t.kind === 'investment'}
									<span class="tag accent">Invested</span>
								{/if}
							</div>
						</li>
					{/each}
				</ul>
			</section>
		{/each}
	</div>
{/if}

<style>
	.days {
		display: grid;
		gap: 18px;
	}
	.heading {
		margin: 0 0 4px;
		color: var(--muted);
		font-size: var(--t-small);
		font-weight: 550;
	}
	ul {
		list-style: none;
		margin: 0;
		padding: 0;
	}
	li {
		display: grid;
		grid-template-columns: auto minmax(0, 1fr) auto;
		align-items: center;
		gap: 12px;
		min-height: 60px;
		padding: 8px 0;
	}
	li + li {
		border-top: 1px solid var(--hairline);
	}
	.text {
		display: grid;
		gap: 2px;
		min-width: 0;
	}
	.who {
		overflow: hidden;
		font-weight: 550;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.sub {
		display: flex;
		gap: 6px;
		min-width: 0;
		color: var(--muted);
		font-size: var(--t-small);
		white-space: nowrap;
	}
	.cat {
		flex: none;
	}
	.acct {
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.acct::before {
		content: '·';
		margin-right: 6px;
	}
	.right {
		display: grid;
		justify-items: end;
		gap: 3px;
	}
	.amount {
		font-weight: 600;
	}
	.amount.pending {
		color: var(--muted);
	}
	.tag {
		display: inline-flex;
		align-items: center;
		gap: 3px;
		padding: 1px 7px;
		border-radius: 999px;
		font-size: var(--t-micro);
		font-weight: 550;
		white-space: nowrap;
	}
	.neutral {
		background: var(--neutral-soft);
		color: var(--muted);
	}
	.positive {
		background: var(--positive-soft);
		color: var(--positive);
	}
	.accent {
		background: var(--accent-soft);
		color: var(--accent);
	}
	.notice {
		background: var(--notice-soft);
		color: var(--notice);
	}
	.empty {
		margin: 4px 0;
		color: var(--muted);
	}
</style>
