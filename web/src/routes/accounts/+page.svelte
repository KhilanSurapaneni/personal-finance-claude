<script lang="ts">
	import { connection } from '#lib/connection.svelte.ts';
	import Command from '#lib/components/Command.svelte';
	import Icon, { type IconName } from '#lib/components/Icon.svelte';
	import LoadState from '#lib/components/LoadState.svelte';
	import Money from '#lib/components/Money.svelte';
	import {
		ApiError,
		getJson,
		type AccountRef,
		type Accounts,
		type Connection,
		type Overview
	} from '#lib/api.ts';
	import { dateTime, longDate } from '#lib/dates.ts';
	import { subtypeLabel } from '#lib/labels.ts';

	let data = $state<Accounts | null>(null);
	let overview = $state<Overview | null>(null);
	let problem = $state<string | null>(null);

	$effect(() => {
		void connection.tick;
		getJson<Accounts>('/api/accounts')
			.then((d) => (data = d))
			.catch((e: unknown) => {
				problem =
					e instanceof ApiError ? (e as ApiError).message : 'Something went wrong loading this.';
			});
		// Summary figures come from the same shared query as Overview (no sums in the UI).
		getJson<Overview>('/api/overview')
			.then((o) => (overview = o))
			.catch((e: unknown) => {
				problem =
					e instanceof ApiError ? (e as ApiError).message : 'Something went wrong loading this.';
			});
	});

	let attention = $derived(
		(data?.connections ?? []).filter((c) => c.fix && c.fix.kind !== 'import')
	);

	function health(c: Connection): { label: string; tone: 'ok' | 'warn' | 'bad' } {
		if (c.source === 'csv') return { label: 'CSV import', tone: 'warn' };
		if (c.fix?.kind === 'gone') return { label: 'Disconnected', tone: 'bad' };
		if (c.status === 'needs_attention') return { label: 'Sign in again', tone: 'bad' };
		if (c.fix?.kind === 'consent') return { label: 'Consent expiring', tone: 'warn' };
		if (c.last_error) return { label: 'Last sync failed', tone: 'warn' };
		return { label: 'Up to date', tone: 'ok' };
	}

	// Types match the shared net-worth query, so a group's total is that query's
	// figure (the same one Overview and Claude show), never a sum made here.
	type Total = 'cash_cents' | 'owed_cents' | 'invested_cents';
	const GROUPS: {
		key: string;
		title: string;
		icon: IconName;
		tone: string;
		total?: Total;
		match: (a: AccountRef) => boolean;
	}[] = [
		{
			key: 'cash',
			title: 'Cash',
			icon: 'wallet',
			tone: 'var(--positive)',
			total: 'cash_cents',
			match: (a) => a.type === 'depository'
		},
		{
			key: 'credit',
			title: 'Credit and loans',
			icon: 'loan',
			tone: 'var(--negative)',
			total: 'owed_cents',
			match: (a) => a.type === 'credit' || a.type === 'loan'
		},
		{
			key: 'invest',
			title: 'Investments',
			icon: 'investments',
			tone: 'var(--accent)',
			total: 'invested_cents',
			match: (a) => a.type === 'investment' || a.type === 'brokerage'
		},
		{
			key: 'other',
			title: 'Other',
			icon: 'dots',
			tone: 'var(--muted)',
			match: (a) => !['depository', 'credit', 'loan', 'investment', 'brokerage'].includes(a.type)
		}
	];
	let groups = $derived(
		GROUPS.map((g) => ({ ...g, accounts: (data?.accounts ?? []).filter(g.match) })).filter(
			(g) => g.accounts.length
		)
	);
	let today = new Date().toLocaleDateString('en-CA');
</script>

<svelte:head><title>Accounts · Finance</title></svelte:head>

{#if !data}
	<LoadState {problem} />
{:else if data.connections.length === 0}
	<section class="panel empty">
		<h2>No banks are linked yet</h2>
		<p class="muted">Link your first bank on the Mac, then run a sync:</p>
		<Command command="uv run python -m sync.cli link" />
	</section>
{:else}
	{#if attention.length}
		<p class="attention" role="status">
			<Icon name="alert" size={18} />
			{attention.length === 1 ? '1 connection needs' : `${attention.length} connections need`} you. The
			command to fix it is under Connections.
		</p>
	{/if}

	<div class="columns">
		{#each groups as g (g.key)}
			<section aria-labelledby="group-{g.key}">
				<h2 id="group-{g.key}" class="section-title">
					{g.title}
					{#if g.total && overview?.balances}
						<span class="total"><Money cents={overview.balances[g.total]} whole /></span>
					{/if}
				</h2>
				<ul class="panel rows">
					{#each g.accounts as a (a.id)}
						<li>
							<span class="tile" style:--c={g.tone} aria-hidden="true">
								<Icon name={g.icon} size={18} />
							</span>
							<div class="text">
								<span class="who">{a.name ?? 'Account'}</span>
								<span class="meta">
									{a.institution} · {subtypeLabel(a.subtype, a.type)}{a.mask ? ` …${a.mask}` : ''}
								</span>
							</div>
							<div class="right">
								<span class="amount">
									{#if a.current_cents !== null}<Money cents={a.current_cents} />{:else}—{/if}
								</span>
								{#if a.is_liability && a.limit_cents !== null}
									<span class="meta">of <Money cents={a.limit_cents} whole /> limit</span>
								{:else if !a.is_liability && a.available_cents !== null && a.available_cents !== a.current_cents}
									<span class="meta"><Money cents={a.available_cents} /> available</span>
								{/if}
								{#if a.balance_date && a.balance_date !== today}
									<span class="meta">as of {longDate(a.balance_date)}</span>
								{/if}
							</div>
						</li>
					{/each}
				</ul>
			</section>
		{/each}

		<section aria-labelledby="connections">
			<h2 id="connections" class="section-title">Connections</h2>
			<ul class="panel rows conns">
				{#each data.connections as c (c.item_id)}
					{@const st = health(c)}
					<li>
						<div class="conn-head">
							<span class="who">{c.institution}</span>
							<span class="status {st.tone}"><span class="dot"></span>{st.label}</span>
						</div>
						{#if c.source === 'csv' || st.tone !== 'ok' || c.consent_expires_on}
							<p class="meta wrap">
								{#if c.source === 'csv'}
									Imported from a file; transactions through {c.data_through
										? longDate(c.data_through)
										: 'nothing yet'}.
								{:else}
									{c.last_synced_at ? `Last synced ${dateTime(c.last_synced_at)}` : 'Never synced'}
									{#if c.last_error}· error <code>{c.last_error}</code>{/if}
									{#if c.consent_expires_on}· access until {longDate(c.consent_expires_on)}{/if}
								{/if}
							</p>
						{/if}
						{#if c.fix}
							<div class="fix">
								<p>{c.fix.message}</p>
								{#if c.fix.command}<Command command={c.fix.command} />{/if}
							</div>
						{/if}
					</li>
				{/each}
			</ul>
		</section>

		{#if data.backup.supported}
			<section aria-labelledby="backups">
				<h2 id="backups" class="section-title">Backups</h2>
				<div class="panel backup">
					<p class="wrap">
						{#if data.backup.last_at}
							Last backup {dateTime(data.backup.last_at)} · {data.backup.count} kept on your Mac
						{:else}
							No backup yet.
						{/if}
					</p>
					{#if data.backup.stale}
						<div class="fix">
							<p>
								Backups run every night while the sync job is running. To make one now, run on your
								Mac:
							</p>
							<Command command={data.backup.command} />
						</div>
					{/if}
				</div>
			</section>
		{/if}
	</div>
{/if}

<style>
	.backup p {
		margin: 0;
	}
	.attention {
		display: flex;
		gap: 10px;
		margin: 0;
		padding: 12px 14px;
		border-radius: var(--radius-sm);
		background: var(--negative-soft);
		color: var(--negative);
		font-size: var(--t-small);
	}
	.empty {
		display: grid;
		gap: 6px;
	}
	.empty h2 {
		font-size: var(--t-section);
	}
	.empty p {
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
		min-height: 64px;
		padding: 8px 0;
	}
	.rows li + li {
		border-top: 1px solid var(--hairline);
	}
	.tile {
		display: grid;
		place-items: center;
		width: 40px;
		height: 40px;
		border-radius: 50%;
		background: color-mix(in srgb, var(--c) 13%, transparent);
		color: var(--c);
	}
	.total {
		font-weight: 650;
		font-variant-numeric: tabular-nums;
	}
	.columns {
		display: grid;
		grid-template-columns: minmax(0, 1fr);
		gap: 28px;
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
		overflow: hidden;
		color: var(--muted);
		font-size: var(--t-small);
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.meta.wrap {
		margin: 4px 0 0;
		white-space: normal;
	}
	.right {
		display: grid;
		justify-items: end;
		gap: 2px;
	}
	.amount {
		font-weight: 600;
	}
	.conns li {
		display: block;
		padding: 14px 0;
	}
	.conn-head {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 12px;
	}
	.status {
		display: inline-flex;
		align-items: center;
		gap: 6px;
		color: var(--muted);
		font-size: var(--t-small);
		font-weight: 550;
		white-space: nowrap;
	}
	.dot {
		width: 8px;
		height: 8px;
		border-radius: 50%;
		background: var(--positive);
	}
	.status.warn {
		color: var(--notice);
	}
	.status.warn .dot {
		background: var(--notice);
	}
	.status.bad {
		color: var(--negative);
	}
	.status.bad .dot {
		background: var(--negative);
	}
	code {
		font-size: 0.85em;
	}
	.fix {
		margin-top: 10px;
		font-size: var(--t-small);
	}
	.fix p {
		margin: 0;
		color: var(--fg-2);
		line-height: 1.5;
	}
	@media (min-width: 1024px) {
		.columns {
			grid-template-columns: repeat(2, minmax(0, 1fr));
			align-items: start;
		}
	}
</style>
