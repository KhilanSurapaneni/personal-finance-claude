<script lang="ts">
	import { connection } from '#lib/connection.svelte.ts';
	import Command from '#lib/components/Command.svelte';
	import Icon from '#lib/components/Icon.svelte';
	import LoadState from '#lib/components/LoadState.svelte';
	import Money from '#lib/components/Money.svelte';
	import { ApiError, getJson, withQuery, type Investments } from '#lib/api.ts';
	import { longDate } from '#lib/dates.ts';
	import { securityTypeLabel, signedPct } from '#lib/labels.ts';

	let data = $state<Investments | null>(null);
	let accountId = $state<number | null>(null);
	let accounts = $state<Investments['accounts']>([]);
	let problem = $state<string | null>(null);

	$effect(() => {
		void connection.tick;
		const id = accountId;
		getJson<Investments>(withQuery('/api/investments', { account_id: id }))
			.then((d) => {
				data = d;
				if (id === null) accounts = d.accounts;
			})
			.catch((e: unknown) => {
				problem =
					e instanceof ApiError ? (e as ApiError).message : 'Something went wrong loading this.';
			});
	});

	let itemIds = $derived([...new Set((data?.accounts ?? []).map((a) => a.item_id))]);
	let balanceTotal = $derived(
		(data?.accounts ?? []).reduce((sum, a) => sum + (a.balance_cents ?? 0), 0)
	);
	const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;
	const colors = 6;
</script>

<svelte:head><title>Investments · Finance</title></svelte:head>

{#if !data}
	<LoadState {problem} />
{:else}
	{#if accounts.length > 1 && data.positions_total > 0}
		<div class="chips" role="group" aria-label="Account">
			<button type="button" aria-pressed={accountId === null} onclick={() => (accountId = null)}>
				All
			</button>
			{#each accounts as a (a.account_id)}
				<button
					type="button"
					aria-pressed={accountId === a.account_id}
					onclick={() => (accountId = a.account_id)}
				>
					{a.account}{a.mask ? ` …${a.mask}` : ''}
				</button>
			{/each}
		</div>
	{/if}

	{#if data.positions_total === 0}
		<section class="hero" aria-labelledby="value">
			<h2 id="value" class="label">Total value</h2>
			{#if data.accounts.length}
				<p class="big"><Money cents={balanceTotal} whole /></p>
				<p class="muted small">From the balances your brokerage reports.</p>
			{/if}
		</section>
		{#if data.accounts.length}
			<section class="panel empty" aria-labelledby="no-holdings">
				<span class="empty-icon"><Icon name="chart" size={22} /></span>
				<h2 id="no-holdings">Holdings aren't available yet</h2>
				<p class="muted">
					Plaid hasn't sent positions, so gain and allocation can't be shown. If this lasts, relink
					the brokerage on your Mac and check its data-sharing settings.
				</p>
				{#each itemIds as id (id)}<Command command="uv run python -m sync.cli relink {id}" />{/each}
			</section>
		{:else}
			<p class="panel muted">No investment accounts are linked.</p>
		{/if}
	{:else}
		<section class="hero" aria-labelledby="value">
			<h2 id="value" class="label">Total value</h2>
			<p class="big"><Money cents={data.total_value_cents} whole /></p>
			{#if data.gain_pct !== null}
				<p class="gain" class:down={data.gain_cents < 0}>
					<span class="pill">
						<Icon
							name={data.gain_cents < 0 ? 'arrowDown' : 'arrowUp'}
							size={14}
							strokeWidth={2.2}
						/>
						<Money cents={Math.abs(data.gain_cents)} />
						<span>{signedPct(data.gain_pct)}</span>
					</span>
					<span class="muted">unrealized</span>
				</p>
			{/if}
			{#if data.value_without_cost_basis_cents}
				<p class="muted small">
					Gain leaves out <Money cents={data.value_without_cost_basis_cents} whole /> with no cost basis
					reported.
				</p>
			{/if}
		</section>

		<section aria-labelledby="alloc">
			<h2 id="alloc" class="section-title">Allocation</h2>
			<div class="panel">
				<div class="stack" aria-hidden="true">
					{#each data.allocation as a, i (a.type)}
						<span style:width="{a.pct ?? 0}%" style:background="var(--chart-{(i % colors) + 1})"
						></span>
					{/each}
				</div>
				<ul class="legend">
					{#each data.allocation as a, i (a.type)}
						<li>
							<span class="swatch" style:background="var(--chart-{(i % colors) + 1})"></span>
							<span class="name">{securityTypeLabel(a.type)}</span>
							<span class="muted">{a.pct?.toFixed(1)}%</span>
							<Money cents={a.value_cents} whole />
						</li>
					{/each}
				</ul>
			</div>
		</section>

		<section aria-labelledby="positions">
			<h2 id="positions" class="section-title">Positions</h2>
			<ul class="panel rows">
				{#each data.positions as p, i (i)}
					<li>
						<span class="ticker" aria-hidden="true">
							{(p.ticker ?? securityTypeLabel(p.type)).slice(0, 4)}
						</span>
						<div class="text">
							<!-- Institution text: plain text only. -->
							<span class="who">{p.name ?? p.ticker ?? securityTypeLabel(p.type)}</span>
							<span class="meta">
								{p.pct?.toFixed(1)}%{#if p.type !== 'cash'}&nbsp;· {+p.quantity.toFixed(4)} shares{/if}
							</span>
						</div>
						<div class="right">
							<span class="amount"><Money cents={p.value_cents} /></span>
							{#if p.gain_cents !== null}
								<span class="delta" class:pos={p.gain_cents >= 0} class:neg={p.gain_cents < 0}>
									{signedPct(p.gain_pct)}
								</span>
							{/if}
						</div>
					</li>
				{/each}
			</ul>
			{#if data.positions_total > data.positions.length}
				<p class="muted small">
					Showing the largest {data.positions.length} of {data.positions_total}.
				</p>
			{/if}
		</section>
	{/if}

	<section aria-labelledby="activity">
		<h2 id="activity" class="section-title">Last 12 months</h2>
		<div class="panel">
			{#if data.activity.transactions === 0}
				<p class="muted">No investment activity.</p>
			{:else}
				<dl class="lead">
					<div>
						<dt>Money added</dt>
						<dd><Money cents={data.activity.money_added_cents} /></dd>
					</div>
					<div>
						<dt>Dividends &amp; interest</dt>
						<dd><Money cents={data.activity.dividends_interest_cents} /></dd>
					</div>
				</dl>
				<details class="more">
					<summary>More activity <Icon name="chevronDown" size={14} /></summary>
					<dl class="grid">
						<div>
							<dt>Withdrawn</dt>
							<dd><Money cents={data.activity.money_withdrawn_cents} /></dd>
						</div>
						<div>
							<dt>Bought</dt>
							<dd><Money cents={data.activity.bought_cents} /></dd>
						</div>
						<div>
							<dt>Sold</dt>
							<dd><Money cents={data.activity.sold_cents} /></dd>
						</div>
						<div>
							<dt>Fees</dt>
							<dd><Money cents={data.activity.fees_cents} /></dd>
						</div>
					</dl>
				</details>
				<p class="muted small">
					{plural(data.activity.transactions, 'transaction')} from {longDate(data.activity.start)} to
					{longDate(data.activity.end)}. Moves in and out of the core cash fund are left out.
				</p>
			{/if}
		</div>
	</section>

	{#if data.accounts.length}
		<section aria-labelledby="accts">
			<h2 id="accts" class="section-title">Accounts</h2>
			<ul class="panel rows">
				{#each data.accounts as a (a.account_id)}
					{@const h = data.holdings_accounts.find((x) => x.account_id === a.account_id)}
					<li>
						<span class="ticker inst" aria-hidden="true">
							<Icon name="investments" size={18} />
						</span>
						<div class="text">
							<span class="who">{a.account}{a.mask ? ` …${a.mask}` : ''}</span>
							<span class="meta">
								{a.institution} · {h
									? `positions as of ${longDate(h.holdings_date)}`
									: 'no positions from Plaid'}
							</span>
						</div>
						<div class="right">
							{#if a.balance_cents !== null}<span class="amount">
									<Money cents={a.balance_cents} />
								</span>{/if}
						</div>
					</li>
				{/each}
			</ul>
		</section>
	{/if}
{/if}

<style>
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
	.small {
		margin: 8px 4px 0;
		font-size: var(--t-small);
		line-height: 1.5;
	}
	.hero .small {
		margin-left: 0;
	}
	.gain {
		display: flex;
		align-items: center;
		gap: 8px;
		margin: 8px 0 0;
		font-size: var(--t-small);
	}
	.pill {
		display: inline-flex;
		align-items: center;
		gap: 4px;
		padding: 3px 9px 3px 7px;
		border-radius: 999px;
		background: var(--positive-soft);
		color: var(--positive);
		font-weight: 600;
	}
	.gain.down .pill {
		background: var(--negative-soft);
		color: var(--negative);
	}
	.empty {
		display: grid;
		justify-items: start;
		gap: 8px;
	}
	.empty h2 {
		font-size: var(--t-section);
		font-weight: 600;
	}
	.empty p {
		margin: 0;
		line-height: 1.5;
	}
	.empty-icon {
		display: grid;
		place-items: center;
		width: 44px;
		height: 44px;
		border-radius: 50%;
		background: var(--accent-soft);
		color: var(--accent);
	}
	.empty :global(.cmd) {
		width: 100%;
	}
	.chips {
		display: flex;
		gap: 8px;
		overflow-x: auto;
		padding-bottom: 2px;
	}
	.chips button {
		flex: none;
		min-height: 40px;
		padding: 0 16px;
		border: 0;
		border-radius: 999px;
		background: var(--surface);
		box-shadow: var(--shadow);
		color: var(--fg-2);
		font-size: var(--t-small);
		font-weight: 550;
		cursor: pointer;
	}
	.chips button[aria-pressed='true'] {
		background: var(--fg);
		color: var(--bg);
	}
	.stack {
		display: flex;
		gap: 3px;
		height: 14px;
		border-radius: 999px;
		overflow: hidden;
	}
	.legend {
		list-style: none;
		margin: 14px 0 0;
		padding: 0;
		display: grid;
		gap: 10px;
	}
	.legend li {
		display: grid;
		grid-template-columns: auto 1fr auto auto;
		gap: 10px;
		align-items: center;
	}
	.swatch {
		width: 10px;
		height: 10px;
		border-radius: 50%;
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
		min-height: 64px;
	}
	.rows li + li {
		border-top: 1px solid var(--hairline);
	}
	.ticker {
		display: grid;
		place-items: center;
		width: 40px;
		height: 40px;
		border-radius: 50%;
		background: var(--accent-soft);
		color: var(--accent);
		font-size: 0.6875rem;
		font-weight: 700;
		letter-spacing: -0.01em;
	}
	.text {
		display: grid;
		gap: 2px;
		min-width: 0;
	}
	.who,
	.name {
		overflow: hidden;
		font-weight: 550;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.meta {
		overflow: hidden;
		color: var(--muted);
		font-size: var(--t-small);
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.right {
		display: grid;
		justify-items: end;
		gap: 2px;
	}
	.amount {
		font-weight: 600;
	}
	.delta {
		font-size: var(--t-small);
		font-weight: 550;
	}
	.pos {
		color: var(--positive);
	}
	.neg {
		color: var(--negative);
	}
	dl {
		margin: 0;
	}
	dt {
		color: var(--muted);
		font-size: var(--t-small);
	}
	dd {
		margin: 2px 0 0;
		font-weight: 650;
	}
	.lead {
		display: grid;
		grid-template-columns: 1fr 1fr;
		gap: 12px;
	}
	.lead dd {
		font-size: 1.25rem;
		letter-spacing: -0.02em;
	}
	.more {
		margin-top: 12px;
	}
	.more summary {
		display: inline-flex;
		align-items: center;
		gap: 4px;
		min-height: 40px;
		color: var(--accent);
		font-size: var(--t-small);
		font-weight: 550;
		list-style: none;
		cursor: pointer;
	}
	.more summary::-webkit-details-marker {
		display: none;
	}
	.grid {
		display: grid;
		grid-template-columns: repeat(2, 1fr);
		gap: 12px;
		padding: 6px 0 4px;
	}
	.panel .small {
		margin: 12px 0 0;
	}
	@media (min-width: 1024px) {
		.big {
			font-size: 3.5rem;
		}
		.grid {
			grid-template-columns: repeat(4, 1fr);
		}
	}
</style>
