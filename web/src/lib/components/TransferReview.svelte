<script lang="ts">
	import { connection, reload } from '#lib/connection.svelte.ts';
	import Command from './Command.svelte';
	import Icon from './Icon.svelte';
	import LoadState from './LoadState.svelte';
	import Money from './Money.svelte';
	import {
		ApiError,
		decisionBody,
		getJson,
		postAction,
		type ReviewItem,
		type ReviewSide,
		type TransferReview
	} from '#lib/api.ts';
	import { shortDate } from '#lib/dates.ts';

	/**
	 * Transfers the matcher isn't sure of: the same queue as Claude's
	 * transfer_review_queue. Each decision is the owner's; it leaves the list at
	 * once and the ledger catches up when the sync job re-runs the rules
	 * (within a minute).
	 */
	let data = $state<TransferReview | null>(null);
	let problem = $state<string | null>(null);
	let busy = $state<string | null>(null);
	let actionProblem = $state<string | null>(null);
	let offline = $derived(connection.offlineSavedAt !== null);

	$effect(() => {
		void connection.tick;
		getJson<TransferReview>('/api/transfers/review')
			.then((d) => {
				data = d;
				problem = null;
			})
			.catch((e: unknown) => {
				problem =
					e instanceof ApiError ? (e as ApiError).message : 'Something went wrong loading this.';
			});
	});

	const TITLE: Record<ReviewItem['kind'], string> = {
		one_sided: 'Transfer with one side',
		unconfirmed: 'Best-guess transfer',
		possible_pair: 'Looks like a transfer?'
	};
	const YES: Record<ReviewItem['kind'], string> = {
		one_sided: 'Yes, a transfer',
		unconfirmed: 'Yes, a transfer',
		possible_pair: 'Yes, pair them'
	};

	function key(i: ReviewItem): string {
		return `${i.kind}:${i.out.txn_id}:${i.in?.txn_id ?? ''}`;
	}

	async function decide(item: ReviewItem, choice: 'yes' | 'no'): Promise<void> {
		if (offline || busy !== null) return;
		busy = key(item);
		actionProblem = null;
		try {
			await postAction('/api/transfers/decide', decisionBody(item, choice));
			reload();
		} catch (e: unknown) {
			actionProblem = e instanceof ApiError ? e.message : 'Not changed.';
		} finally {
			busy = null;
		}
	}
</script>

{#snippet side(s: ReviewSide)}
	<div class="side">
		<span class="dir" class:in={s.amount_cents < 0}>{s.amount_cents < 0 ? 'In' : 'Out'}</span>
		<div class="text">
			<!-- Third-party text: plain text only, never {@html}. -->
			<span class="who">{s.text ?? 'No description'}</span>
			<span class="meta">{s.account ?? 'Unknown account'} · {shortDate(s.date)}</span>
		</div>
		<span class="amt"><Money cents={Math.abs(s.amount_cents)} /></span>
	</div>
{/snippet}

{#if !data}
	<LoadState {problem} />
{:else}
	{#if data.rules_pending}
		<p class="panel notice" role="status">
			<Icon name="refresh" size={16} />
			Saved. Spending and income update within a minute, when your Mac's sync job re-runs the rules.
		</p>
	{/if}
	{#if actionProblem}
		<p class="panel notice bad" role="alert">{actionProblem}</p>
	{/if}

	{#if data.items.length === 0}
		<p class="panel muted">Nothing to review. Every transfer has both sides or your decision.</p>
	{:else}
		<p class="muted small intro">
			{data.total === 1 ? '1 to check' : `${data.total} to check`}. A transfer between your own
			accounts isn't spending or income; everything else is.
		</p>
		<ul class="items">
			{#each data.items as item (key(item))}
				<li class="panel">
					<h3>{TITLE[item.kind]}</h3>
					<p class="small muted">{item.explanation}</p>
					{@render side(item.out)}
					{#if item.in}{@render side(item.in)}{/if}
					<div class="actions">
						<button
							type="button"
							class="btn primary"
							disabled={offline || busy !== null}
							onclick={() => decide(item, 'yes')}
						>
							{busy === key(item) ? 'Saving…' : YES[item.kind]}
						</button>
						<button
							type="button"
							class="btn"
							disabled={offline || busy !== null}
							onclick={() => decide(item, 'no')}
						>
							Not a transfer
						</button>
					</div>
				</li>
			{/each}
		</ul>
		{#if data.total > data.items.length}
			<p class="muted small">Showing the newest {data.items.length}.</p>
		{/if}
	{/if}

	{#if offline}
		<p class="small muted">You're offline, so decisions can't be saved right now.</p>
	{/if}
	<section class="panel undo" aria-labelledby="undo">
		<h2 id="undo" class="box-title">Changed your mind?</h2>
		<p class="small">Decisions stay through every sync. To undo one, ask Claude, or on your Mac:</p>
		<Command command={data.undo_command} />
	</section>
{/if}

<style>
	.intro {
		margin: 0 4px;
	}
	.items {
		display: grid;
		gap: 12px;
		margin: 0;
		padding: 0;
		list-style: none;
	}
	.items h3 {
		margin: 0;
		font-size: 1rem;
		font-weight: 650;
	}
	.items .small {
		margin: 2px 0 8px;
	}
	.side {
		display: grid;
		grid-template-columns: auto minmax(0, 1fr) auto;
		align-items: center;
		gap: 10px;
		min-height: 52px;
		border-top: 1px solid var(--hairline);
	}
	.dir {
		min-width: 36px;
		padding: 2px 6px;
		border-radius: 999px;
		background: var(--hairline);
		color: var(--muted);
		font-size: var(--t-micro);
		font-weight: 650;
		text-align: center;
	}
	.dir.in {
		background: var(--accent-soft);
		color: var(--accent);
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
	.amt {
		font-weight: 600;
	}
	.actions {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		margin-top: 10px;
	}
	.btn {
		min-height: 36px;
		padding: 0 14px;
		border: 1px solid var(--hairline);
		border-radius: 999px;
		background: var(--surface);
		color: var(--fg);
		font: inherit;
		font-size: var(--t-small);
		font-weight: 600;
		cursor: pointer;
	}
	.btn.primary {
		border-color: var(--accent);
		background: var(--accent);
		color: var(--on-accent);
	}
	.btn:disabled {
		opacity: 0.5;
		cursor: not-allowed;
	}
	.notice {
		display: flex;
		align-items: center;
		gap: 8px;
		margin: 0;
	}
	.notice.bad {
		color: var(--negative);
	}
	.undo {
		margin-top: 4px;
	}
</style>
