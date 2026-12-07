<script lang="ts">
	import { connection } from '#lib/connection.svelte.ts';
	import Command from './Command.svelte';
	import Icon, { type IconName } from './Icon.svelte';
	import LoadState from './LoadState.svelte';
	import Money from './Money.svelte';
	import { ApiError, getJson, withQuery, type Upcoming, type UpcomingItem } from '#lib/api.ts';
	import { dayHeading, longDate } from '#lib/dates.ts';

	/**
	 * Bills, card payments and income coming up: the same list and totals as
	 * Claude's upcoming_obligations. View only; changes go through Claude or the CLI.
	 */
	const ranges = [30, 45, 90] as const;
	let days = $state<(typeof ranges)[number]>(45);
	let data = $state<Upcoming | null>(null);
	let problem = $state<string | null>(null);

	$effect(() => {
		void connection.tick;
		getJson<Upcoming>(withQuery('/api/upcoming', { days }))
			.then((d) => {
				data = d;
				problem = null;
			})
			.catch((e: unknown) => {
				problem =
					e instanceof ApiError ? (e as ApiError).message : 'Something went wrong loading this.';
			});
	});

	const ICON: Record<UpcomingItem['kind'], IconName> = {
		card_statement: 'accounts',
		rent: 'home',
		tuition: 'calendar',
		bill: 'repeat',
		income: 'arrowDown'
	};

	/** Items grouped by date (already in date order from the API). */
	let byDay = $derived.by(() => {
		const groups: { date: string; items: UpcomingItem[] }[] = [];
		for (const item of data?.items ?? []) {
			const last = groups[groups.length - 1];
			if (last && last.date === item.date) last.items.push(item);
			else groups.push({ date: item.date, items: [item] });
		}
		return groups;
	});

	function title(i: UpcomingItem): string {
		return i.label ?? i.payee ?? (i.kind === 'card_statement' ? `${i.account} payment` : i.type);
	}
</script>

{#if !data}
	<LoadState {problem} rows={5} />
{:else}
	<section class="summary panel" aria-labelledby="totals">
		<h2 id="totals" class="sr-only">Totals</h2>
		<dl>
			<div>
				<dt>Going out</dt>
				<dd><Money cents={data.money_out_cents} whole /></dd>
			</div>
			<div>
				<dt>Coming in</dt>
				<dd class="in"><Money cents={data.money_in_cents} whole /></dd>
			</div>
			<div>
				<dt>Before next income</dt>
				<dd><Money cents={data.money_out_before_next_income_cents} whole /></dd>
			</div>
		</dl>
		<p class="muted small">
			{#if data.next_income}
				Next income {longDate(data.next_income.date)}:
				<Money cents={data.next_income.amount_cents} asFlow />.
			{:else}
				No income expected in this period.
			{/if}
			Through {longDate(data.end)}.
		</p>
		<div class="segmented range" role="group" aria-label="How far ahead">
			{#each ranges as r (r)}
				<button type="button" aria-pressed={days === r} onclick={() => (days = r)}>{r} days</button>
			{/each}
		</div>
	</section>

	{#if data.cards_without_a_due_date.length}
		<section class="panel notice" aria-labelledby="no-due">
			<h2 id="no-due" class="box-title"><Icon name="alert" size={18} />Cards with no due date</h2>
			<p class="small">Owed but not in the list or totals until you say when they're paid.</p>
			<ul class="plain">
				{#each data.cards_without_a_due_date as c (c.account_id)}
					<li>
						<p><strong>{c.account}</strong> · <Money cents={c.owed_cents} /> owed</p>
						<p class="small">{c.claude} Or on your Mac:</p>
						<Command command={c.command} />
					</li>
				{/each}
			</ul>
		</section>
	{/if}

	{#if byDay.length === 0}
		<p class="panel muted">Nothing expected in the next {days} days.</p>
	{:else}
		{#each byDay as g (g.date)}
			<section aria-label={dayHeading(g.date)}>
				<h2 class="section-title">{dayHeading(g.date)}</h2>
				<ul class="panel rows">
					{#each g.items as i (i.obligation_id)}
						<li>
							<span class="tile" class:in={i.amount_cents < 0}>
								<Icon name={ICON[i.kind]} size={18} />
							</span>
							<div class="text">
								<span class="who">{title(i)}</span>
								<span class="meta">
									{i.type}{i.repeats !== 'once' ? ` · ${i.repeats}` : ''}{i.kind ===
										'card_statement' && i.paid_from
										? ` · from ${i.paid_from}`
										: i.account
											? ` · ${i.account}`
											: ''}
								</span>
								{#if i.late}
									<span class="late">Expected, not seen yet</span>
								{/if}
							</div>
							<span class="amt">
								<Money cents={i.amount_cents} asFlow />
								{#if i.estimated}<span class="est" title={i.amount_basis}>est.</span>{/if}
							</span>
						</li>
					{/each}
				</ul>
			</section>
		{/each}
	{/if}

	<section class="panel edit" aria-labelledby="change">
		<h2 id="change" class="box-title">Something wrong?</h2>
		<p class="small">{data.edit.claude} Or see every bill on your Mac:</p>
		<Command command={data.edit.command} />
	</section>

	<p class="muted small note">{data.note.replace('`late`', '"Expected, not seen yet"')}</p>
{/if}

<style>
	section + section,
	.summary + section,
	.note {
		margin-top: 20px;
	}
	.sr-only {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip: rect(0 0 0 0);
	}
	dl {
		display: grid;
		grid-template-columns: repeat(3, minmax(0, 1fr));
		gap: 12px;
		margin: 0;
	}
	dt {
		color: var(--muted);
		font-size: var(--t-small);
	}
	dd {
		margin: 2px 0 0;
		font-size: 1.25rem;
		font-weight: 650;
		font-variant-numeric: tabular-nums;
	}
	dd.in {
		color: var(--positive);
	}
	.small {
		margin: 8px 0;
		font-size: var(--t-small);
		line-height: 1.5;
	}
	.range {
		margin-top: 6px;
	}
	.notice {
		background: var(--notice-soft);
		box-shadow: none;
		color: var(--notice);
	}
	.notice p,
	.notice strong {
		color: var(--fg);
	}
	.box-title {
		display: flex;
		align-items: center;
		gap: 8px;
		font-size: var(--t-section);
		font-weight: 600;
	}
	.plain {
		list-style: none;
		margin: 0;
		padding: 0;
	}
	.plain li + li {
		margin-top: 14px;
	}
	.plain p {
		margin: 0;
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
	.late {
		color: var(--notice);
		font-size: var(--t-small);
		font-weight: 550;
	}
	.amt {
		display: grid;
		justify-items: end;
		font-weight: 600;
		font-variant-numeric: tabular-nums;
	}
	.est {
		color: var(--muted);
		font-size: var(--t-micro);
		font-weight: 500;
	}
	.edit {
		box-shadow: none;
		background: var(--surface-2);
	}
	.note {
		margin: 16px 4px 0;
	}
	@media (min-width: 1024px) {
		section,
		.note {
			max-width: 760px;
		}
	}
</style>
