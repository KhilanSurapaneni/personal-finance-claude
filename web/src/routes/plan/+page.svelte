<script lang="ts">
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { connection } from '#lib/connection.svelte.ts';
	import TransferReview from '#lib/components/TransferReview.svelte';
	import UpcomingView from '#lib/components/UpcomingView.svelte';
	import ForecastChart from '#lib/components/ForecastChart.svelte';
	import Icon from '#lib/components/Icon.svelte';
	import LoadState from '#lib/components/LoadState.svelte';
	import Money from '#lib/components/Money.svelte';
	import { ApiError, getJson, withQuery, type CashPoint, type Forecast } from '#lib/api.ts';
	import { longDate, shortDate, todayIso } from '#lib/dates.ts';
	import { parseDollars } from '#lib/money.ts';

	const ranges = [30, 60, 90] as const;

	type View = 'forecast' | 'upcoming' | 'review';
	const views: { value: View; label: string }[] = [
		{ value: 'forecast', label: 'Forecast' },
		{ value: 'upcoming', label: 'Upcoming' },
		{ value: 'review', label: 'Review' }
	];
	// The view lives in the URL (?view=upcoming), like Spending's views.
	let view = $derived<View>(
		views.find((v) => v.value === page.url.searchParams.get('view'))?.value ?? 'forecast'
	);
	function setView(v: View): void {
		const query = v === 'forecast' ? '' : `?view=${v}`;
		// eslint-disable-next-line svelte/no-navigation-without-resolve -- resolved path plus a query string
		goto(`${resolve('/plan')}${query}`, { replaceState: true });
	}

	let days = $state<(typeof ranges)[number]>(60);
	let data = $state<Forecast | null>(null);
	let problem = $state<string | null>(null);
	let scrub = $state<CashPoint | null>(null);

	// "Can I afford it?" form; `asked` is what the shown answer is for.
	let amountText = $state('');
	let onDate = $state(todayIso());
	let asked = $state<{ cents: number; date: string } | null>(null);
	let formError = $state<string | null>(null);

	function message(e: unknown): string {
		return e instanceof ApiError ? (e as ApiError).message : 'Something went wrong loading this.';
	}

	$effect(() => {
		void connection.tick;
		if (view !== 'forecast') return;
		const want = { days, purchase_cents: asked?.cents, purchase_date: asked?.date };
		getJson<Forecast>(withQuery('/api/forecast', want))
			.then((d) => {
				data = d;
				problem = null;
			})
			.catch((e: unknown) => (problem = message(e)));
	});

	let lastDay = $derived(data?.end ?? todayIso());

	function ask(event: SubmitEvent): void {
		event.preventDefault();
		const cents = parseDollars(amountText);
		if (cents === null || Number.isNaN(cents) || cents <= 0) {
			formError = 'Enter an amount, like 1200 or 1,200.50.';
			return;
		}
		if (onDate < todayIso() || onDate > lastDay) {
			formError = `Pick a date between today and ${longDate(lastDay)}.`;
			return;
		}
		formError = null;
		asked = { cents, date: onDate };
	}

	function clearAnswer(): void {
		asked = null;
		amountText = '';
		formError = null;
	}

	let shown = $derived(
		scrub ?? (data ? { date: data.start, cash_cents: data.cash_now_cents } : null)
	);
	let purchase = $derived(data?.purchase ?? null);
</script>

<svelte:head><title>Plan · Finance</title></svelte:head>

<div class="segmented views" role="tablist" aria-label="Plan views">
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

{#if view === 'upcoming'}
	<UpcomingView />
{:else if view === 'review'}
	<TransferReview />
{:else if !data}
	<LoadState {problem} rows={5} />
{:else}
	<section class="hero" aria-labelledby="cash-title">
		<p id="cash-title" class="eyebrow">
			{scrub ? `Projected cash · ${longDate(scrub.date)}` : 'Cash now'}
		</p>
		<p class="big">
			{#if shown}<Money cents={shown.cash_cents} whole />{/if}
		</p>
		<div class="facts">
			<span>
				Lowest <strong><Money cents={data.lowest.cash_cents} whole /></strong> on {shortDate(
					data.lowest.date
				)}
			</span>
			<span>
				Floor <strong><Money cents={data.safety_floor.cents} whole /></strong>
			</span>
		</div>
		<ForecastChart
			points={data.daily_cash}
			floor={data.safety_floor.cents}
			onscrub={(p) => (scrub = p)}
		/>
		<div class="segmented range" role="group" aria-label="How far ahead">
			{#each ranges as r (r)}
				<button type="button" aria-pressed={days === r} onclick={() => (days = r)}>{r} days</button>
			{/each}
		</div>
	</section>

	<section aria-labelledby="afford">
		<h2 id="afford" class="section-title">Can I afford it?</h2>
		<form class="panel afford" onsubmit={ask} novalidate>
			<label>
				<span>Amount</span>
				<input
					type="text"
					inputmode="decimal"
					autocomplete="off"
					placeholder="$1,200"
					bind:value={amountText}
				/>
			</label>
			<label>
				<span>On</span>
				<input type="date" min={todayIso()} max={lastDay} bind:value={onDate} />
			</label>
			<button type="submit" class="primary">Check</button>
			{#if formError}<p class="form-error" role="alert">{formError}</p>{/if}
		</form>
		{#if purchase && asked}
			<div class="panel answer" class:no={!purchase.stays_above_floor} role="status">
				<p class="verdict">
					<Icon name={purchase.stays_above_floor ? 'check' : 'alert'} size={20} />
					{#if purchase.stays_above_floor}
						Yes. Cash stays above your floor.
					{:else}
						Not without going under your floor.
					{/if}
				</p>
				<p>
					With <Money cents={purchase.amount_cents} /> on {longDate(purchase.date)}, the lowest
					point is
					<strong><Money cents={purchase.lowest.cash_cents} /></strong> on {longDate(
						purchase.lowest.date
					)},
					{#if purchase.stays_above_floor}
						<Money cents={purchase.room_above_floor_cents} /> above the floor.
					{:else}
						<Money cents={-purchase.room_above_floor_cents} /> below the floor.
					{/if}
				</p>
				<p class="muted">
					The most you could spend that day and stay above the floor:
					<strong><Money cents={purchase.most_that_day_cents} /></strong>.
				</p>
				<button type="button" class="text-button" onclick={clearAnswer}>Clear</button>
			</div>
		{:else}
			<p class="muted hint">
				You could spend <Money cents={data.can_spend_today_cents} /> today and stay above the floor through
				{longDate(data.end)}.
			</p>
		{/if}
	</section>

	<section aria-labelledby="drivers">
		<h2 id="drivers" class="section-title">What moves it</h2>
		<ul class="panel rows">
			<li>
				<span class="tile"><Icon name="spending" size={18} /></span>
				<div class="text">
					<span class="who">Everyday spending</span>
					<span class="meta">
						Average per day over the last {data.everyday_spending.based_on_days} days
					</span>
				</div>
				<span class="amt"><Money cents={data.everyday_spending.per_day_cents} />/day</span>
			</li>
			{#each data.events as e, i (i)}
				<li>
					<span class="tile" class:in={e.amount_cents < 0}>
						<Icon name={e.amount_cents < 0 ? 'arrowDown' : 'calendar'} size={18} />
					</span>
					<div class="text">
						<span class="who">{e.payee ?? e.what}</span>
						<span class="meta">
							{shortDate(e.date)}{e.payee ? ` · ${e.what}` : ''}{e.account ? ` · ${e.account}` : ''}
							{#if e.note}· {e.note}{/if}
						</span>
					</div>
					<span class="amt"><Money cents={e.amount_cents} asFlow /></span>
				</li>
			{:else}
				<li class="none muted">No bills, card payments or income expected in this period.</li>
			{/each}
		</ul>
		{#if data.safety_floor.source}
			<p class="muted hint">Floor: {data.safety_floor.source}.</p>
		{/if}
	</section>

	{#if data.not_counted.length}
		<section class="panel notes" aria-labelledby="not-counted">
			<h2 id="not-counted" class="box-title"><Icon name="info" size={18} />Not counted</h2>
			<ul>
				{#each data.not_counted as n (n)}<li>{n}</li>{/each}
			</ul>
		</section>
	{/if}

	<details class="panel how">
		<summary>How this is worked out</summary>
		<ul>
			{#each data.assumptions as a (a)}<li>{a}</li>{/each}
		</ul>
		<p class="muted">The same numbers Claude uses for "can I afford it?".</p>
	</details>
{/if}

<style>
	.views {
		display: grid;
		width: 100%;
		max-width: 320px;
		margin-bottom: 8px;
	}
	section + section,
	section + details,
	.notes {
		margin-top: 24px;
	}
	.hero {
		margin: 4px 4px 0;
	}
	.eyebrow {
		margin: 0;
		color: var(--muted);
		font-size: var(--t-small);
		font-weight: 550;
	}
	.big {
		margin: 2px 0 6px;
		font-size: var(--t-hero);
		font-weight: 700;
		letter-spacing: -0.035em;
		line-height: 1.05;
	}
	.facts {
		display: flex;
		flex-wrap: wrap;
		gap: 4px 16px;
		margin-bottom: 16px;
		color: var(--muted);
		font-size: var(--t-small);
	}
	.facts strong {
		color: var(--fg);
		font-weight: 600;
	}
	.range {
		margin-top: 14px;
	}
	.afford {
		display: grid;
		grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) auto;
		align-items: end;
		gap: 12px;
	}
	label {
		display: grid;
		gap: 4px;
		color: var(--muted);
		font-size: var(--t-small);
		font-weight: 550;
	}
	input {
		min-height: 44px;
		width: 100%;
		padding: 0 12px;
		border: 1px solid var(--hairline);
		border-radius: var(--radius-sm);
		background: var(--surface-2);
		color: var(--fg);
		font-size: var(--t-body);
	}
	.primary {
		min-height: 44px;
		padding: 0 18px;
		border: 0;
		border-radius: 999px;
		background: var(--accent);
		color: var(--on-accent, #fff);
		font-weight: 600;
		cursor: pointer;
	}
	.form-error {
		grid-column: 1 / -1;
		margin: 0;
		color: var(--negative);
		font-size: var(--t-small);
	}
	.answer {
		margin-top: 12px;
		background: var(--positive-soft);
		box-shadow: none;
	}
	.answer.no {
		background: var(--negative-soft);
	}
	.answer p {
		margin: 0 0 8px;
		line-height: 1.5;
	}
	.verdict {
		display: flex;
		align-items: center;
		gap: 8px;
		font-weight: 650;
		color: var(--positive);
	}
	.answer.no .verdict {
		color: var(--negative);
	}
	.hint {
		margin: 10px 4px 0;
		font-size: var(--t-small);
		line-height: 1.5;
	}
	.rows {
		list-style: none;
		margin: 0;
		padding: 6px 20px;
	}
	.rows li {
		display: grid;
		grid-template-columns: auto minmax(0, 1fr) auto;
		align-items: center;
		gap: 12px;
		min-height: 60px;
		padding: 8px 0;
	}
	.rows li + li {
		border-top: 1px solid var(--hairline);
	}
	.rows li.none {
		display: block;
		min-height: 0;
		padding: 14px 0;
	}
	.tile {
		display: grid;
		place-items: center;
		width: 38px;
		height: 38px;
		border-radius: 50%;
		background: var(--surface-2);
		color: var(--muted);
	}
	.tile.in {
		background: var(--positive-soft);
		color: var(--positive);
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
		color: var(--muted);
		font-size: var(--t-small);
	}
	.amt {
		font-weight: 600;
		font-variant-numeric: tabular-nums;
	}
	.notes {
		background: var(--notice-soft);
		box-shadow: none;
		color: var(--notice);
	}
	.box-title {
		display: flex;
		align-items: center;
		gap: 8px;
		font-size: var(--t-section);
		font-weight: 600;
	}
	.notes ul,
	.how ul {
		margin: 8px 0 0;
		padding-left: 20px;
		line-height: 1.5;
		font-size: var(--t-small);
	}
	.notes li {
		color: var(--fg);
	}
	.how summary {
		font-weight: 600;
		cursor: pointer;
	}
	.how p {
		margin: 8px 0 0;
		font-size: var(--t-small);
	}
	@media (max-width: 480px) {
		.afford {
			grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
		}
		.primary {
			grid-column: 1 / -1;
		}
	}
	@media (min-width: 1024px) {
		section,
		details {
			max-width: 760px;
		}
	}
</style>
