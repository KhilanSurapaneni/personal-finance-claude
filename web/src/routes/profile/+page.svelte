<script lang="ts">
	import { connection, reload } from '#lib/connection.svelte.ts';
	import Icon from '#lib/components/Icon.svelte';
	import LoadState from '#lib/components/LoadState.svelte';
	import {
		ApiError,
		getJson,
		postAction,
		type Fact,
		type FactResult,
		type Profile
	} from '#lib/api.ts';
	import { longDate } from '#lib/dates.ts';
	import { topicLabel } from '#lib/labels.ts';
	import { maskDollars } from '#lib/money.ts';
	import { privacy } from '#lib/privacy.svelte.ts';

	let data = $state<Profile | null>(null);
	let problem = $state<string | null>(null);

	$effect(() => {
		void connection.tick;
		getJson<Profile>('/api/profile')
			.then((d) => (data = d))
			.catch((e: unknown) => {
				problem =
					e instanceof ApiError ? (e as ApiError).message : 'Something went wrong loading this.';
			});
	});

	function byTopic(facts: Fact[]): [string, Fact[]][] {
		const groups: Record<string, Fact[]> = {};
		for (const f of facts) (groups[f.topic] ??= []).push(f);
		return Object.entries(groups);
	}

	function shown(text: string | null): string {
		return privacy.hidden ? maskDollars(text ?? '') : (text ?? '');
	}

	function subject(s: string): string {
		const t = s.replace(/_/g, ' ');
		return t.charAt(0).toUpperCase() + t.slice(1);
	}

	// Actions (Phase 5): never while showing saved data, never queued for later.
	let busy = $state<number | null>(null);
	let actionProblem = $state<string | null>(null);
	let done = $state<string | null>(null);
	let offline = $derived(connection.offlineSavedAt !== null);

	async function act(f: Fact, action: 'approve' | 'reject'): Promise<void> {
		if (offline || busy !== null) return;
		busy = f.id;
		actionProblem = null;
		done = null;
		try {
			await postAction<FactResult>(`/api/facts/${f.id}/${action}`);
			done = action === 'approve' ? 'Approved. Claude can use it now.' : 'Rejected.';
			reload();
		} catch (e: unknown) {
			actionProblem = e instanceof ApiError ? e.message : 'Not changed.';
		} finally {
			busy = null;
		}
	}

	let byClaude = $derived((data?.active ?? []).filter((f) => f.approved_by === 'claude').length);
</script>

<svelte:head><title>Profile · Finance</title></svelte:head>

{#if !data}
	<LoadState {problem} />
{:else}
	<section class="intro">
		<h2>What Claude knows about you</h2>
		<p class="muted">
			Approved facts. Claude and the cash forecast use only these.
			{#if byClaude}
				<span class="claude-count">
					<Icon name="sparkle" size={14} />
					{byClaude} approved by Claude at your request
				</span>
			{/if}
		</p>
	</section>

	{#if data.pending.length}
		<section class="panel pending-box" aria-labelledby="pending">
			<h2 id="pending" class="box-title">
				<Icon name="alert" size={18} />
				{data.pending.length === 1
					? '1 fact waiting for review'
					: `${data.pending.length} facts waiting for review`}
			</h2>
			<p class="small">
				Not approved: Claude doesn't use these or treat them as true. They may come from merchant
				names or memos written by other people, so check each one.
			</p>
			<ul class="facts">
				{#each data.pending as f (f.id)}
					<li>
						<p class="text pending">{shown(f.fact)}</p>
						<p class="meta">
							{topicLabel(f.topic)} · {subject(f.subject)} · {f.confidence} confidence
							{#if f.event_date}· on {longDate(f.event_date)}{/if}
							{#if f.proposed_on}· proposed {longDate(f.proposed_on)}{/if}
						</p>
						<div class="actions">
							<button
								type="button"
								class="btn primary"
								disabled={offline || busy !== null}
								onclick={() => act(f, 'approve')}
							>
								{busy === f.id ? 'Saving…' : 'Approve'}
							</button>
							<button
								type="button"
								class="btn"
								disabled={offline || busy !== null}
								onclick={() => act(f, 'reject')}
							>
								Reject
							</button>
						</div>
					</li>
				{/each}
			</ul>
			{#if offline}
				<p class="small">You're offline, so facts can't be approved or rejected right now.</p>
			{/if}
		</section>
	{/if}

	{#if actionProblem}
		<p class="panel notice bad" role="alert">{actionProblem}</p>
	{:else if done}
		<p class="panel notice" role="status">{done}</p>
	{/if}

	{#if data.active.length === 0}
		<p class="panel muted">No approved facts yet.</p>
	{:else}
		{#each byTopic(data.active) as [topic, facts] (topic)}
			<details class="topic" open>
				<summary class="section-title">
					<span>{topicLabel(topic)} <span class="count">{facts.length}</span></span>
					<span class="chev"><Icon name="chevronDown" size={18} /></span>
				</summary>
				<ul class="panel facts">
					{#each facts as f (f.id)}
						<li>
							<!-- Plain text only, never {@html}. -->
							<p class="text">{shown(f.fact)}</p>
							<p class="meta">
								{subject(f.subject)}
								{#if f.event_date}· on {longDate(f.event_date)}{/if}
								{#if f.expires_on}· until {longDate(f.expires_on)}{/if}
								· {f.proposed_by === 'owner' ? 'added by you' : 'proposed by Claude'}
							</p>
							{#if f.approved_by === 'claude'}
								<p class="meta by-claude">
									<Icon name="sparkle" size={13} />
									Approved by Claude{f.approved_on ? ` · ${longDate(f.approved_on)}` : ''}
								</p>
							{:else if f.approved_on}
								<p class="meta">Approved by you · {longDate(f.approved_on)}</p>
							{/if}
							<div class="actions">
								<button
									type="button"
									class="btn quiet"
									disabled={offline || busy !== null}
									onclick={() => act(f, 'reject')}
								>
									{busy === f.id ? 'Saving…' : 'Reject'}
								</button>
							</div>
						</li>
					{/each}
				</ul>
			</details>
		{/each}
	{/if}

	{#if !data.pending.length}
		<p class="muted small center">Nothing waiting for review.</p>
	{/if}
{/if}

<style>
	.intro {
		margin: 0 4px;
	}
	.intro h2 {
		font-size: 1.25rem;
		font-weight: 650;
		letter-spacing: -0.02em;
	}
	.intro p {
		margin: 4px 0 0;
		line-height: 1.6;
	}
	.claude-count {
		display: inline-flex;
		align-items: center;
		gap: 4px;
		padding: 1px 9px;
		border-radius: 999px;
		background: var(--accent-soft);
		color: var(--accent);
		font-size: var(--t-small);
		font-weight: 550;
		white-space: nowrap;
	}
	.pending-box {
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
	.pending-box .facts li {
		border-color: color-mix(in srgb, var(--notice) 20%, transparent);
	}
	.pending-box .text {
		color: var(--fg);
	}
	.small {
		margin: 8px 0;
		font-size: var(--t-small);
		line-height: 1.5;
	}
	.center {
		text-align: center;
	}
	.topic summary {
		cursor: pointer;
		list-style: none;
	}
	.topic summary::-webkit-details-marker {
		display: none;
	}
	.count {
		margin-left: 4px;
		color: var(--muted);
		font-weight: 500;
	}
	.chev {
		display: inline-flex;
		color: var(--muted);
		transition: transform 0.2s var(--ease);
	}
	.topic:not([open]) .chev {
		transform: rotate(-90deg);
	}
	.facts {
		list-style: none;
		margin: 0;
	}
	ul.panel.facts {
		padding: 4px 20px;
	}
	.facts li {
		padding: 14px 0;
	}
	.facts li + li {
		border-top: 1px solid var(--hairline);
	}
	.text {
		margin: 0;
		line-height: 1.5;
		overflow-wrap: anywhere;
	}
	.text.pending {
		font-style: italic;
	}
	.meta {
		margin: 4px 0 0;
		color: var(--muted);
		font-size: var(--t-small);
	}
	.by-claude {
		display: inline-flex;
		align-items: center;
		gap: 4px;
		color: var(--accent);
		font-weight: 550;
	}
	@media (min-width: 1024px) {
		.intro,
		.topic,
		.pending-box,
		.center {
			max-width: 760px;
		}
	}
	.actions {
		display: flex;
		gap: 8px;
		margin-top: 8px;
	}
	.btn {
		min-height: 36px;
		padding: 0 14px;
		border: 1px solid var(--hairline);
		border-radius: 999px;
		background: var(--surface, transparent);
		color: var(--fg);
		font: inherit;
		font-size: var(--t-small);
		font-weight: 600;
		cursor: pointer;
	}
	.btn.primary {
		border-color: var(--accent);
		background: var(--accent);
		color: var(--on-accent, #fff);
	}
	.btn.quiet {
		min-height: 30px;
		color: var(--muted);
	}
	.btn:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}
	.notice {
		margin: 0;
	}
	.notice.bad {
		color: var(--negative);
	}
</style>
