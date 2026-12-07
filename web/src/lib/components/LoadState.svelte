<script lang="ts">
	import { reload } from '#lib/connection.svelte.ts';
	import Icon from './Icon.svelte';

	/**
	 * Loading skeleton or a load error with a retry. `rows` sets how many
	 * placeholder rows the skeleton shows so the layout doesn't jump much.
	 */
	let { problem = null, rows = 4 }: { problem?: string | null; rows?: number } = $props();
</script>

{#if problem}
	<div class="panel error" role="alert">
		<Icon name="alert" size={20} />
		<div>
			<p>{problem}</p>
			<button type="button" class="text-button" onclick={reload}>Try again</button>
		</div>
	</div>
{:else}
	<div class="skeleton" aria-busy="true" aria-label="Loading">
		<span class="block hero"></span>
		<div class="panel">
			{#each [...Array(rows).keys()] as i (i)}
				<div class="row">
					<span class="block circle"></span>
					<span class="block line"></span>
					<span class="block amount"></span>
				</div>
			{/each}
		</div>
	</div>
{/if}

<style>
	.error {
		display: flex;
		gap: 12px;
		color: var(--negative);
	}
	.error p {
		margin: 0;
		color: var(--fg);
	}
	.error .text-button {
		padding: 0;
		min-height: 36px;
	}
	.skeleton {
		display: grid;
		gap: 16px;
	}
	.block {
		display: block;
		border-radius: 8px;
		background: var(--surface-2);
	}
	@media (prefers-reduced-motion: no-preference) {
		.block {
			animation: pulse 1.4s ease-in-out infinite;
		}
	}
	@keyframes pulse {
		50% {
			opacity: 0.55;
		}
	}
	.hero {
		width: 55%;
		height: 56px;
	}
	.row {
		display: grid;
		grid-template-columns: 40px 1fr 64px;
		align-items: center;
		gap: 12px;
		padding: 10px 0;
	}
	.circle {
		width: 40px;
		height: 40px;
		border-radius: 50%;
	}
	.line,
	.amount {
		height: 14px;
	}
</style>
