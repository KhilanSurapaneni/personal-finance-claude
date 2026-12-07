<script lang="ts">
	import type { Setup } from '#lib/api.ts';
	import { screenNote, stageCopy } from '#lib/setup.ts';
	import Command from './Command.svelte';
	import Icon from './Icon.svelte';

	/**
	 * First run: instead of empty charts and $0.00, say where setup stands and
	 * the next step, with the exact command to run on the host.
	 */
	let { setup, path }: { setup: Setup; path: string } = $props();
	let copy = $derived(stageCopy(setup.stage));
	let next = $derived(setup.next_step?.key);
</script>

<section class="guide" aria-labelledby="setup-title">
	<div class="intro">
		<h2 id="setup-title">{copy.title}</h2>
		<p>{copy.summary}</p>
		<p class="note">{screenNote(path)}</p>
	</div>
	<ol class="panel steps">
		{#each setup.steps as step, i (step.key)}
			<li class:done={step.done} class:next={step.key === next}>
				<span class="mark" aria-hidden="true">
					{#if step.done}<Icon name="check" size={16} strokeWidth={2.4} />{:else}{i + 1}{/if}
				</span>
				<div class="body">
					<p class="title">
						{step.title}
						<span class="sr-only">{step.done ? '(done)' : '(to do)'}</span>
					</p>
					{#if !step.done}
						<p class="detail">{step.detail}</p>
						{#if step.command && step.key === next}<Command command={step.command} />{/if}
					{/if}
				</div>
			</li>
		{/each}
	</ol>
	<div class="wizard">
		<p>Or let the setup wizard walk you through every step (safe to run again):</p>
		<Command command={setup.wizard} />
	</div>
	<p class="hint">
		<Icon name="info" size={16} />
		<span>
			Run these on the computer that hosts the app. This page updates when you come back to it or
			pull to refresh.
		</span>
	</p>
</section>

<style>
	.guide {
		display: grid;
		gap: 16px;
	}
	.intro {
		display: grid;
		gap: 6px;
	}
	h2 {
		font-size: 1.375rem;
		font-weight: 700;
		letter-spacing: -0.02em;
	}
	.intro p {
		margin: 0;
		color: var(--fg-2);
		line-height: 1.5;
	}
	.intro .note {
		color: var(--muted);
		font-size: var(--t-small);
	}
	.steps {
		display: grid;
		gap: 4px;
		margin: 0;
		padding: 8px 16px;
		list-style: none;
	}
	li {
		display: grid;
		grid-template-columns: 28px minmax(0, 1fr);
		gap: 12px;
		padding: 12px 0;
	}
	li + li {
		border-top: 1px solid var(--hairline);
	}
	.mark {
		display: grid;
		place-items: center;
		width: 28px;
		height: 28px;
		border-radius: 50%;
		background: var(--surface-2);
		color: var(--muted);
		font-size: var(--t-small);
		font-weight: 650;
	}
	.done .mark {
		background: var(--positive-soft);
		color: var(--positive);
	}
	.next .mark {
		background: var(--accent);
		color: var(--on-accent);
	}
	.body p {
		margin: 0;
	}
	.title {
		padding-top: 3px;
		font-weight: 600;
	}
	.done .title {
		color: var(--muted);
		font-weight: 500;
	}
	.detail {
		margin-top: 4px !important;
		color: var(--fg-2);
		font-size: var(--t-small);
		line-height: 1.5;
	}
	.wizard p {
		margin: 0;
		color: var(--fg-2);
		font-size: var(--t-small);
	}
	.hint {
		display: flex;
		gap: 8px;
		align-items: flex-start;
		margin: 0;
		color: var(--muted);
		font-size: var(--t-small);
		line-height: 1.5;
	}
	.sr-only {
		position: absolute;
		width: 1px;
		height: 1px;
		overflow: hidden;
		clip: rect(0 0 0 0);
		white-space: nowrap;
	}
</style>
