<script lang="ts">
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { connection } from '#lib/connection.svelte.ts';
	import { untrack } from 'svelte';
	import Icon from '#lib/components/Icon.svelte';
	import LoadState from '#lib/components/LoadState.svelte';
	import CategoryList from '#lib/components/CategoryList.svelte';
	import Money from '#lib/components/Money.svelte';
	import MonthBars from '#lib/components/MonthBars.svelte';
	import TransactionList from '#lib/components/TransactionList.svelte';
	import {
		ApiError,
		getJson,
		withQuery,
		type Accounts,
		type Recurring,
		type SubscriptionChangeKind,
		type SpendingMonths,
		type Transactions
	} from '#lib/api.ts';
	import { daysBefore, longDate, monthLabel, shortDate, todayIso } from '#lib/dates.ts';
	import { categoryLabel } from '#lib/labels.ts';
	import { parseDollars } from '#lib/money.ts';

	type View = 'months' | 'search' | 'recurring';
	const views: { value: View; label: string }[] = [
		{ value: 'months', label: 'By month' },
		{ value: 'search', label: 'Transactions' },
		{ value: 'recurring', label: 'Recurring' }
	];
	const PAGE = 100;

	// The view lives in the URL (?view=search), so Back, reload and links keep it.
	let view = $derived<View>(
		(views.find((v) => v.value === page.url.searchParams.get('view'))?.value ?? 'months') as View
	);
	function setView(v: View): void {
		const query = v === 'months' ? '' : `?view=${v}`;
		// eslint-disable-next-line svelte/no-navigation-without-resolve -- resolved path plus a query string
		goto(`${resolve('/spending')}${query}`, { replaceState: true });
	}
	let problem = $state<string | null>(null);

	function fail(e: unknown): void {
		problem =
			e instanceof ApiError ? (e as ApiError).message : 'Something went wrong loading this.';
	}

	// --- By month -------------------------------------------------------------
	let monthCount = $state(6);
	let months = $state<SpendingMonths | null>(null);
	let selectedMonth = $state<string | null>(null);
	let selectedCategory = $state<string | null>(null);
	let drill = $state<Transactions | null>(null);
	let drillLimit = $state(PAGE);

	$effect(() => {
		void connection.tick;
		const count = monthCount;
		getJson<SpendingMonths>(withQuery('/api/spending/months', { months: count }))
			.then((m) => {
				months = m;
				const last = m.months[m.months.length - 1];
				if (!selectedMonth || !m.months.some((x) => x.month === selectedMonth))
					selectedMonth = last?.month ?? null;
			})
			.catch(fail);
	});

	let month = $derived(months?.months.find((m) => m.month === selectedMonth) ?? null);

	$effect(() => {
		void connection.tick;
		const m = month;
		const category = selectedCategory;
		const limit = drillLimit;
		if (!m || !category) {
			drill = null;
			return;
		}
		getJson<Transactions>(
			withQuery('/api/transactions', {
				start: m.start,
				end: m.end,
				category,
				spend_only: true,
				limit
			})
		)
			.then((t) => (drill = t))
			.catch(fail);
	});

	function pickMonth(m: string): void {
		selectedMonth = m;
		selectedCategory = null;
		drillLimit = PAGE;
	}

	function pickCategory(c: string): void {
		selectedCategory = selectedCategory === c ? null : c;
		drillLimit = PAGE;
	}

	// --- Search ---------------------------------------------------------------
	let accounts = $state<Accounts | null>(null);
	let form = $state({
		start: daysBefore(todayIso(), 29),
		end: todayIso(),
		q: '',
		account: '',
		min: '',
		max: ''
	});
	let formError = $state<string | null>(null);
	let results = $state<Transactions | null>(null);
	let searchLimit = $state(PAGE);
	let searching = $state(false);
	let showFilters = $state(false);
	let filterCount = $derived(
		[form.account, form.min, form.max].filter(Boolean).length +
			(form.start !== daysBefore(todayIso(), 29) || form.end !== todayIso() ? 1 : 0)
	);

	$effect(() => {
		if (view === 'search' && !accounts)
			getJson<Accounts>('/api/accounts').then((a) => (accounts = a), fail);
		if (view === 'search' && !results) untrack(() => search());
	});

	async function search(limit = PAGE): Promise<void> {
		const min = parseDollars(form.min);
		const max = parseDollars(form.max);
		if (Number.isNaN(min) || Number.isNaN(max)) {
			formError = 'Amounts must be dollars, like 25 or 25.50.';
			return;
		}
		if (form.start && form.end && form.start > form.end) {
			formError = 'The start date is after the end date.';
			return;
		}
		formError = null;
		searching = true;
		searchLimit = limit;
		try {
			results = await getJson<Transactions>(
				withQuery('/api/transactions', {
					start: form.start,
					end: form.end,
					q: form.q.trim(),
					account_id: form.account,
					min_cents: min,
					max_cents: max,
					limit
				})
			);
		} catch (e) {
			fail(e);
		} finally {
			searching = false;
		}
	}

	function submit(event: SubmitEvent): void {
		event.preventDefault();
		search();
	}

	// --- Recurring ------------------------------------------------------------
	let recurring = $state<Recurring | null>(null);
	const CHANGE_LABEL: Record<SubscriptionChangeKind, string> = {
		new: 'first charged',
		price_up: 'changed',
		price_down: 'changed',
		stopped: 'last charged'
	};
	const CHANGE_TAG: Record<SubscriptionChangeKind, string> = {
		new: 'New',
		price_up: 'Price up',
		price_down: 'Price down',
		stopped: 'Stopped'
	};
	$effect(() => {
		void connection.tick;
		if (view === 'recurring')
			getJson<Recurring>('/api/recurring').then((r) => (recurring = r), fail);
	});

	// Refresh re-runs the current search.
	let lastTick = connection.tick;
	$effect(() => {
		const tick = connection.tick;
		if (tick !== lastTick) {
			lastTick = tick;
			if (results) untrack(() => search(searchLimit));
		}
	});

	const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;

	let upcoming = $derived(
		[...(recurring?.charges ?? [])].sort((a, b) => a.next_date.localeCompare(b.next_date))
	);
	/** First letter of a merchant name for its round monogram (plain text). */
	function initial(name: string | null): string {
		const ch = (name ?? '').trim().match(/[A-Za-z0-9]/)?.[0];
		return ch ? ch.toUpperCase() : '•';
	}
</script>

<svelte:head><title>Spending · Finance</title></svelte:head>

<div class="segmented views" role="tablist" aria-label="Spending views">
	{#each views as v (v.value)}
		<button
			type="button"
			role="tab"
			aria-selected={view === v.value}
			onclick={() => setView(v.value)}
		>
			{v.label}
		</button>
	{/each}
</div>

{#if view === 'months'}
	{#if !months}
		<LoadState {problem} />
	{:else}
		<div class="months">
			<section class="panel per-month" aria-labelledby="per-month">
				<div class="head">
					<h2 id="per-month" class="title">Per month</h2>
					<div class="segmented small" role="group" aria-label="Months shown">
						{#each [6, 12] as n (n)}
							<button
								type="button"
								aria-pressed={monthCount === n}
								onclick={() => (monthCount = n)}
							>
								{n}M
							</button>
						{/each}
					</div>
				</div>
				<MonthBars months={months.months} selected={selectedMonth ?? ''} onselect={pickMonth} />
			</section>

			{#if month}
				<section aria-labelledby="month-detail">
					<h2 id="month-detail" class="section-title">
						{monthLabel(month.month, true)}{month.partial ? ' so far' : ''}
						<span class="total"><Money cents={month.total_cents} /></span>
					</h2>
					<div class="panel cats">
						{#if month.categories.length}
							<CategoryList
								categories={month.categories}
								onselect={pickCategory}
								selected={selectedCategory}
								{expanded}
							/>
						{:else}
							<p class="muted">No spending this month.</p>
						{/if}
					</div>
					<details class="method">
						<summary><Icon name="info" size={14} /> How this is counted</summary>
						<p>
							Plaid's category labels. Spending is net of refunds; transfers between your own
							accounts are left out. Money in on a payment app that may be someone paying you back
							is labeled, not subtracted.
						</p>
					</details>
				</section>
			{/if}
		</div>
	{/if}
{:else if view === 'search'}
	<section class="finder" aria-label="Find transactions">
		<form onsubmit={submit}>
			<div class="searchbar">
				<label class="field">
					<Icon name="search" size={18} />
					<span class="sr">Merchant or description</span>
					<input
						type="search"
						bind:value={form.q}
						maxlength="100"
						placeholder="Search transactions"
						enterkeyhint="search"
					/>
				</label>
				<button
					type="button"
					class="filter-toggle"
					aria-expanded={showFilters}
					aria-controls="filters"
					onclick={() => (showFilters = !showFilters)}
				>
					Filters{filterCount ? ` · ${filterCount}` : ''}
				</button>
			</div>
			{#if showFilters}
				<div id="filters" class="filters panel">
					<label>
						<span>From</span>
						<input type="date" bind:value={form.start} />
					</label>
					<label>
						<span>To</span>
						<input type="date" bind:value={form.end} />
					</label>
					<label class="wide">
						<span>Account</span>
						<select bind:value={form.account}>
							<option value="">All accounts</option>
							{#each accounts?.accounts ?? [] as a (a.id)}
								<option value={String(a.id)}>
									{a.institution} · {a.name ?? 'Account'}{a.mask ? ` …${a.mask}` : ''}
								</option>
							{/each}
						</select>
					</label>
					<label>
						<span>Min $</span>
						<input inputmode="decimal" bind:value={form.min} placeholder="0" />
					</label>
					<label>
						<span>Max $</span>
						<input inputmode="decimal" bind:value={form.max} placeholder="Any" />
					</label>
					<button type="submit" class="primary wide" disabled={searching}>
						{searching ? 'Searching…' : 'Apply'}
					</button>
				</div>
			{/if}
			{#if formError}<p class="form-error" role="alert">{formError}</p>{/if}
		</form>
	</section>

	{#if problem && !results}
		<LoadState {problem} />
	{:else if results}
		<section aria-label="Results">
			<div class="summary">
				<div class="lead">
					<span class="muted">Net spend</span>
					<strong><Money cents={results.totals.net_spend_cents} /></strong>
				</div>
				<div class="sidecar">
					<span>Out <Money cents={results.totals.out_cents} /></span>
					<span>In <Money cents={results.totals.in_cents} asFlow={false} /></span>
				</div>
			</div>
			<p class="caption">
				{plural(results.totals.matches, 'transaction')} · {longDate(results.filters.start)} – {longDate(
					results.filters.end
				)}{results.totals.pending
					? ` · ${plural(results.totals.pending, 'pending transaction')}`
					: ''}. Transfers between your own accounts are left out.
			</p>
			<div class="panel list">
				<TransactionList transactions={results.transactions} />
				{#if results.totals.matches > results.totals.returned && searchLimit < 500}
					<button
						type="button"
						class="text-button more"
						onclick={() => search(Math.min(500, searchLimit + PAGE))}
					>
						Show more
					</button>
				{/if}
			</div>
		</section>
	{:else}
		<LoadState />
	{/if}
{:else if !recurring}
	<LoadState {problem} />
{:else}
	<section aria-labelledby="recurring">
		<div class="recur-hero">
			<h2 id="recurring" class="muted">Recurring each month</h2>
			<p class="big"><Money cents={recurring.monthly_total_cents} /></p>
			<p class="muted">About <Money cents={recurring.annualized_cents} whole /> a year</p>
		</div>
		{#if recurring.changes.length}
			<h3 class="section-title">What changed</h3>
			<ul class="panel recurring">
				{#each recurring.changes as c, i (i)}
					<li>
						<span class="mono" aria-hidden="true">{initial(c.merchant)}</span>
						<div class="text">
							<span class="who">{c.merchant ?? 'Unknown'}</span>
							<span class="meta">
								<span>{c.account}</span>
								<span>{CHANGE_LABEL[c.change]} {shortDate(c.date)}</span>
							</span>
						</div>
						<div class="right">
							<span class="amount"><Money cents={c.amount_cents} /></span>
							{#if c.previous_cents !== null}
								<span class="next">was <Money cents={c.previous_cents} /></span>
							{/if}
							<span class="tag {c.change}">{CHANGE_TAG[c.change]}</span>
						</div>
					</li>
				{/each}
			</ul>
			<p class="caption">
				New monthly charges, price changes since the last charge, and steady ones that stopped.
			</p>
		{/if}
		{#if recurring.charges.length === 0}
			<p class="panel muted">
				No recurring charges found yet. They show up after 3 months of similar charges.
			</p>
		{:else}
			<h3 class="section-title">Coming up</h3>
			<ul class="panel recurring">
				{#each upcoming as c, i (i)}
					<li>
						<span class="mono" aria-hidden="true">{initial(c.merchant)}</span>
						<div class="text">
							<span class="who">{c.merchant ?? 'Unknown'}</span>
							<span class="meta">
								<span>{c.account}</span>
								{#if c.min_cents !== c.max_cents}
									<span>varies <Money cents={c.min_cents} />–<Money cents={c.max_cents} /></span>
								{/if}
							</span>
						</div>
						<div class="right">
							<span class="amount"><Money cents={c.amount_cents} /></span>
							<span class="next">{shortDate(c.next_date)}</span>
						</div>
					</li>
				{/each}
			</ul>
			<p class="caption">
				Detected from 3+ months of similar charges at the same merchant; next dates are estimates.
			</p>
		{/if}
	</section>
{/if}

{#snippet expanded(category: string)}
	{#if drill && month}
		<p class="caption">
			{plural(drill.totals.matches, 'transaction')} · net <Money
				cents={drill.totals.net_spend_cents}
			/>
			in {categoryLabel(category)}, {monthLabel(month.month)}
		</p>
		<TransactionList transactions={drill.transactions} />
		{#if drill.totals.matches > drill.totals.returned && drillLimit < 500}
			<button
				type="button"
				class="text-button"
				onclick={() => (drillLimit = Math.min(500, drillLimit + PAGE))}
			>
				Show more
			</button>
		{/if}
	{:else}
		<p class="caption">Loading…</p>
	{/if}
{/snippet}

<style>
	.views {
		display: grid;
		width: 100%;
		max-width: 420px;
	}
	.head {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 12px;
		margin-bottom: 14px;
	}
	.title {
		font-size: var(--t-section);
		font-weight: 600;
	}
	.segmented.small button {
		min-height: 32px;
		padding: 0 12px;
	}
	.total {
		font-weight: 650;
		font-variant-numeric: tabular-nums;
	}
	.cats {
		padding: 8px;
	}
	.cats :global(.empty) {
		padding: 8px 0;
	}
	.method {
		margin: 10px 4px 0;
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
	.caption {
		margin: 0 4px 10px;
		color: var(--muted);
		font-size: var(--t-small);
		line-height: 1.5;
	}

	/* Transactions finder: one field first, filters on demand. */
	.searchbar {
		display: flex;
		gap: 8px;
	}
	.field {
		flex: 1;
		display: flex;
		align-items: center;
		gap: 8px;
		min-width: 0;
		padding: 0 14px;
		border-radius: 999px;
		background: var(--surface);
		box-shadow: var(--shadow);
		color: var(--muted);
	}
	.field input {
		flex: 1;
		min-width: 0;
		min-height: 46px;
		border: 0;
		background: none;
		color: var(--fg);
		font-size: 1rem; /* 16px: stops iOS zooming into the field */
		outline: none;
	}
	.field:focus-within {
		box-shadow:
			0 0 0 2px var(--accent),
			var(--shadow);
	}
	.sr {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip-path: inset(50%);
	}
	.filter-toggle {
		flex: none;
		min-height: 46px;
		padding: 0 16px;
		border: 0;
		border-radius: 999px;
		background: var(--surface);
		box-shadow: var(--shadow);
		font-size: var(--t-small);
		font-weight: 600;
		cursor: pointer;
	}
	.filter-toggle[aria-expanded='true'] {
		background: var(--accent-soft);
		color: var(--accent);
	}
	.filters {
		display: grid;
		grid-template-columns: 1fr 1fr;
		gap: 12px;
		margin-top: 10px;
	}
	.filters label {
		display: grid;
		gap: 4px;
		min-width: 0;
		color: var(--muted);
		font-size: var(--t-small);
	}
	.wide {
		grid-column: 1 / -1;
	}
	.filters input,
	.filters select {
		width: 100%;
		min-width: 0;
		min-height: 44px;
		padding: 0 12px;
		border: 0;
		border-radius: var(--radius-sm);
		background: var(--surface-2);
		color: var(--fg);
		font-size: 1rem;
	}
	.primary {
		min-height: 46px;
		border: 0;
		border-radius: 999px;
		background: var(--accent);
		color: var(--on-accent);
		font-weight: 650;
		cursor: pointer;
	}
	.primary:disabled {
		opacity: 0.6;
	}
	.form-error {
		margin: 8px 4px 0;
		color: var(--negative);
		font-size: var(--t-small);
	}
	.summary {
		display: flex;
		align-items: flex-end;
		justify-content: space-between;
		flex-wrap: wrap;
		gap: 8px 16px;
		margin: 0 4px 6px;
	}
	.lead {
		display: grid;
	}
	.lead span {
		font-size: var(--t-small);
	}
	.lead strong {
		font-size: 1.75rem;
		font-weight: 650;
		letter-spacing: -0.03em;
	}
	.sidecar {
		display: flex;
		gap: 14px;
		color: var(--muted);
		font-size: var(--t-small);
	}
	.list {
		padding-top: 14px;
	}
	.more {
		display: block;
		margin: 4px auto 0;
	}

	/* Recurring */
	.recur-hero {
		margin: 0 4px 24px;
	}
	.recur-hero h2 {
		font-size: var(--t-body);
		font-weight: 550;
	}
	.recur-hero p {
		margin: 2px 0 0;
		font-size: var(--t-small);
	}
	.recur-hero .big {
		font-size: 2.5rem;
		font-weight: 650;
		letter-spacing: -0.04em;
		color: var(--fg);
	}
	.recurring {
		list-style: none;
		margin: 0 0 10px;
		padding: 6px 20px;
	}
	.recurring li {
		display: grid;
		grid-template-columns: auto minmax(0, 1fr) auto;
		align-items: center;
		gap: 12px;
		min-height: 64px;
	}
	.tag {
		padding: 1px 8px;
		border-radius: 999px;
		background: var(--accent-soft);
		color: var(--accent);
		font-size: var(--t-small);
		font-weight: 600;
	}
	.tag.price_up {
		background: var(--negative-soft);
		color: var(--negative);
	}
	.tag.stopped {
		background: var(--hairline);
		color: var(--muted);
	}
	.recurring li + li {
		border-top: 1px solid var(--hairline);
	}
	.mono {
		display: grid;
		place-items: center;
		width: 40px;
		height: 40px;
		border-radius: 50%;
		background: var(--accent-soft);
		color: var(--accent);
		font-weight: 650;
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
	.meta {
		display: flex;
		gap: 8px;
		min-width: 0;
		overflow: hidden;
		color: var(--muted);
		font-size: var(--t-small);
		white-space: nowrap;
	}
	.meta span:first-child {
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.right {
		display: grid;
		justify-items: end;
		gap: 2px;
	}
	.amount {
		font-weight: 600;
	}
	.next {
		color: var(--muted);
		font-size: var(--t-small);
	}
	.months {
		display: grid;
		grid-template-columns: minmax(0, 1fr);
		gap: 28px;
	}
	@media (min-width: 1024px) {
		.months {
			grid-template-columns: minmax(0, 1fr) minmax(0, 1.15fr);
			align-items: start;
		}
		.per-month {
			position: sticky;
			top: 96px;
		}
		.finder,
		.finder + section {
			max-width: 760px;
		}
	}
</style>
