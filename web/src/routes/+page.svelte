<script lang="ts">
	import { resolve } from '$app/paths';
	import { connection } from '#lib/connection.svelte.ts';
	import CategoryList from '#lib/components/CategoryList.svelte';
	import Icon from '#lib/components/Icon.svelte';
	import LoadState from '#lib/components/LoadState.svelte';
	import Money from '#lib/components/Money.svelte';
	import NetWorthChart from '#lib/components/NetWorthChart.svelte';
	import TransactionList from '#lib/components/TransactionList.svelte';
	import { daysBefore, longDate, monthLabel, todayIso } from '#lib/dates.ts';
	import {
		ApiError,
		getJson,
		withQuery,
		type NetWorth,
		type NetWorthPoint,
		type NetWorthRange,
		type Overview,
		type Transactions
	} from '#lib/api.ts';

	const ranges: { value: NetWorthRange; label: string }[] = [
		{ value: '3m', label: '3M' },
		{ value: '6m', label: '6M' },
		{ value: '12m', label: '1Y' },
		{ value: 'all', label: 'All' }
	];
	const MIN_POINTS = 7;
	const RECENT = 12;

	let overview = $state<Overview | null>(null);
	let trend = $state<NetWorth | null>(null);
	let recent = $state<Transactions | null>(null);
	let range = $state<NetWorthRange>('12m');
	let scrub = $state<NetWorthPoint | null>(null);
	let problem = $state<string | null>(null);

	function message(e: unknown): string {
		return e instanceof ApiError ? (e as ApiError).message : 'Something went wrong loading this.';
	}

	$effect(() => {
		void connection.tick;
		getJson<Overview>('/api/overview')
			.then((o) => (overview = o))
			.catch((e: unknown) => (problem = message(e)));
	});

	$effect(() => {
		void connection.tick;
		const wanted = range;
		getJson<NetWorth>(`/api/net-worth?range=${wanted}`)
			.then((t) => {
				if (t.range === range) trend = t;
			})
			.catch((e: unknown) => (problem = message(e)));
	});

	$effect(() => {
		void connection.tick;
		const end = todayIso();
		getJson<Transactions>(
			withQuery('/api/transactions', { start: daysBefore(end, 44), end, limit: RECENT })
		)
			.then((t) => (recent = t))
			.catch((e: unknown) => (problem = message(e)));
	});

	let mtd = $derived(overview?.month_to_date);
	let balances = $derived(overview?.balances ?? null);
	let rangeLabel = $derived(ranges.find((r) => r.value === trend?.range)?.label ?? '');
	let enoughHistory = $derived((trend?.points.length ?? 0) >= MIN_POINTS);
</script>

<svelte:head><title>Overview · Finance</title></svelte:head>

{#if !overview}
	<LoadState {problem} rows={5} />
{:else}
	<div class="grid">
		<section class="hero" aria-labelledby="nw">
			<h2 id="nw" class="label">Net worth</h2>
			{#if balances}
				<p class="big" aria-live="polite">
					<Money cents={scrub?.net_worth_cents ?? balances.net_worth_cents} whole />
				</p>
				<div class="hero-meta">
					{#if scrub}
						<span class="when">{longDate(scrub.date)}</span>
					{:else if trend?.change_cents != null && enoughHistory}
						<span class="change" class:down={trend.change_cents < 0}>
							<Icon
								name={trend.change_cents < 0 ? 'arrowDown' : 'arrowUp'}
								size={14}
								strokeWidth={2.2}
							/>
							<Money cents={Math.abs(trend.change_cents)} whole />
						</span>
						<span class="when">past {rangeLabel === 'All' ? 'all time' : rangeLabel}</span>
					{:else}
						<span class="when">Today</span>
					{/if}
				</div>
			{:else}
				<p class="muted">No balances yet. They appear after the first sync.</p>
			{/if}

			{#if trend}
				<div class="chart">
					<NetWorthChart
						points={trend.points}
						onscrub={(p) => (scrub = p)}
						minPoints={MIN_POINTS}
					/>
				</div>
				{#if enoughHistory || range !== '12m'}
					<div class="segmented ranges" role="group" aria-label="Trend range">
						{#each ranges as r (r.value)}
							<button
								type="button"
								aria-pressed={range === r.value}
								onclick={() => (range = r.value)}
							>
								{r.label}
							</button>
						{/each}
					</div>
				{/if}
			{/if}
		</section>

		{#if balances}
			<section class="balances" aria-labelledby="bal">
				<h2 id="bal" class="section-title">Balances</h2>
				<ul class="panel rows">
					<li>
						<span class="dot" style:background="var(--cat-received)"></span>
						<span>Cash</span>
						<Money cents={balances.cash_cents} whole />
					</li>
					<li>
						<span class="dot" style:background="var(--accent)"></span>
						<span>Invested</span>
						<Money cents={balances.invested_cents} whole />
					</li>
					<li>
						<span class="dot" style:background="var(--negative)"></span>
						<span>Credit owed</span>
						<Money cents={balances.owed_cents} whole />
					</li>
				</ul>
			</section>
		{/if}

		<section class="recent" aria-labelledby="recent">
			<h2 id="recent" class="section-title">
				Recent
				<a href="{resolve('/spending')}?view=search">
					See all <Icon name="chevronRight" size={14} />
				</a>
			</h2>
			<div class="panel">
				{#if recent}
					<TransactionList
						transactions={recent.transactions}
						empty="No transactions in the last 45 days."
					/>
				{:else}
					<p class="muted">Loading…</p>
				{/if}
			</div>
		</section>

		{#if mtd}
			<section class="month" aria-labelledby="mtd">
				<h2 id="mtd" class="section-title">
					{monthLabel(mtd.start.slice(0, 7), true)} so far
					<a href={resolve('/spending')}>Spending <Icon name="chevronRight" size={14} /></a>
				</h2>
				<div class="panel">
					<dl class="flows">
						<div class="spent">
							<dt>Spent</dt>
							<dd><Money cents={mtd.spend_cents} whole /></dd>
						</div>
						<div>
							<dt>Income</dt>
							<dd class="in"><Money cents={mtd.income_cents} whole /></dd>
						</div>
						<div>
							<dt>Net</dt>
							<dd class:neg={mtd.net_cents < 0}><Money cents={mtd.net_cents} whole /></dd>
						</div>
					</dl>

					{#each overview.notes as note, i (i)}
						<a class="note" href="{resolve('/spending')}?view=recurring">
							{note}
							<Icon name="chevronRight" size={14} />
						</a>
					{/each}

					{#if mtd.categories.length}
						<div class="cats">
							<CategoryList categories={mtd.categories} limit={4} />
						</div>
						{#if mtd.categories.length > 4}
							<a class="more" href={resolve('/spending')}>
								All {mtd.categories.length} categories <Icon name="chevronRight" size={14} />
							</a>
						{/if}
					{:else}
						<p class="muted">No spending yet this month.</p>
					{/if}

					<details class="method">
						<summary><Icon name="info" size={14} /> How this is counted</summary>
						<p>
							Plaid's category labels. Spending is net of refunds; transfers between your own
							accounts are left out.
							{#if mtd.invested_cents}Invested this month: <Money
									cents={mtd.invested_cents}
								/>.{/if}
							{#if mtd.possible_reimbursements_cents}
								<Money cents={mtd.possible_reimbursements_cents} /> came in on payment apps that may be
								people paying you back (not subtracted).
							{/if}
							{#if mtd.pending_count}
								Includes {mtd.pending_count} pending transaction{mtd.pending_count === 1
									? ''
									: 's'}.
							{/if}
						</p>
					</details>
				</div>
			</section>
		{/if}
	</div>
{/if}

<style>
	.grid {
		display: grid;
		grid-template-columns: minmax(0, 1fr);
		gap: 28px;
	}
	.label {
		color: var(--muted);
		font-size: var(--t-body);
		font-weight: 550;
	}
	.big :global(.hidden) {
		color: var(--fg);
		letter-spacing: -0.02em;
	}
	.big {
		margin: 2px 0 0;
		font-size: var(--t-hero);
		font-weight: 650;
		letter-spacing: -0.04em;
		line-height: 1.05;
		font-variant-numeric: tabular-nums;
	}
	.hero-meta {
		display: flex;
		align-items: center;
		gap: 8px;
		min-height: 28px;
		margin-top: 6px;
		font-size: var(--t-small);
	}
	.change {
		display: inline-flex;
		align-items: center;
		gap: 3px;
		padding: 3px 9px 3px 7px;
		border-radius: 999px;
		background: var(--positive-soft);
		color: var(--positive);
		font-weight: 600;
	}
	.change.down {
		background: var(--negative-soft);
		color: var(--negative);
	}
	.when {
		color: var(--muted);
	}
	.chart {
		margin-top: 18px;
	}
	.ranges {
		display: grid;
		margin-top: 14px;
	}
	.rows {
		list-style: none;
		margin: 0;
		padding: 6px 20px;
	}
	.rows li {
		display: grid;
		grid-template-columns: auto 1fr auto;
		align-items: center;
		gap: 12px;
		min-height: 52px;
		font-weight: 550;
	}
	.rows li + li {
		border-top: 1px solid var(--hairline);
	}
	.rows li :global(.money) {
		font-weight: 600;
	}
	.dot {
		width: 10px;
		height: 10px;
		border-radius: 50%;
	}
	.recent .panel {
		padding-top: 14px;
	}
	.flows {
		display: grid;
		grid-template-columns: 1.4fr 1fr 1fr;
		gap: 12px;
		margin: 0 0 8px;
	}
	.flows dt {
		color: var(--muted);
		font-size: var(--t-small);
	}
	.flows dd {
		margin: 2px 0 0;
		font-size: 1.125rem;
		font-weight: 650;
		letter-spacing: -0.02em;
	}
	.flows .spent dd {
		font-size: 1.625rem;
	}
	.flows dd.in :global(.money:not(.hidden)) {
		color: var(--positive);
	}
	.flows dd.neg {
		color: var(--negative);
	}
	.cats {
		margin: 8px -8px 0;
	}
	.more {
		display: inline-flex;
		align-items: center;
		gap: 2px;
		min-height: 40px;
		font-size: var(--t-small);
		font-weight: 550;
		text-decoration: none;
	}
	.method {
		margin-top: 8px;
		color: var(--muted);
		font-size: var(--t-small);
	}
	.method summary {
		display: inline-flex;
		align-items: center;
		gap: 5px;
		min-height: 36px;
		list-style: none;
		cursor: pointer;
	}
	.method summary::-webkit-details-marker {
		display: none;
	}
	.method p {
		margin: 2px 0 0;
		line-height: 1.5;
	}

	@media (min-width: 1024px) {
		.grid {
			grid-template-columns: minmax(0, 1.65fr) minmax(300px, 1fr);
			grid-template-areas:
				'hero balances'
				'hero month'
				'recent month';
			align-items: start;
			gap: 28px 28px;
		}
		.hero {
			grid-area: hero;
			padding: 24px 24px 20px;
			border-radius: var(--radius);
			background: var(--surface);
			box-shadow: var(--shadow);
		}
		.balances {
			grid-area: balances;
		}
		.month {
			grid-area: month;
		}
		.recent {
			grid-area: recent;
		}
		.big {
			font-size: 3.5rem;
		}
		.ranges {
			display: inline-grid;
		}
	}
	.note {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 8px;
		margin-top: 12px;
		padding: 10px 12px;
		border-radius: 12px;
		background: var(--accent-soft);
		color: var(--accent);
		font-size: var(--t-small);
		font-weight: 550;
		text-decoration: none;
	}
</style>
