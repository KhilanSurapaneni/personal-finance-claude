<script lang="ts">
	import { resolve } from '$app/paths';
	import { connection } from '#lib/connection.svelte.ts';
	import { getJson, type Health } from '#lib/api.ts';
	import { clearSavedData, savedCount } from '#lib/offline.ts';
	import Icon from '#lib/components/Icon.svelte';
	import { privacy, toggleHidden } from '#lib/privacy.svelte.ts';

	let saved = $state<number | null>(null);
	let message = $state<string | null>(null);
	let confirming = $state(false);

	async function count(): Promise<void> {
		saved = await savedCount();
	}

	$effect(() => {
		count();
	});

	let review = $state<Health['to_review'] | null>(null);
	$effect(() => {
		void connection.tick;
		getJson<Health>('/api/health')
			.then((h) => (review = h.to_review))
			.catch(() => (review = null));
	});

	async function clear(): Promise<void> {
		confirming = false;
		await clearSavedData();
		message =
			'Saved data removed from this device. It is saved again the next time you open a screen.';
		await count();
	}
</script>

<svelte:head><title>Settings · Finance</title></svelte:head>

<section aria-labelledby="you">
	<h2 id="you" class="section-title">You</h2>
	<a class="panel group link" href={resolve('/profile')}>
		<div class="row">
			<span class="tile"><Icon name="profile" size={18} /></span>
			<div class="text">
				<p class="label">What Claude knows about you</p>
				<p class="hint">
					{review?.facts
						? `${review.facts} ${review.facts === 1 ? 'fact' : 'facts'} waiting for review`
						: 'Your approved facts and anything waiting for review'}
				</p>
			</div>
			{#if review?.facts}<span class="count">{review.facts}</span>{/if}
			<Icon name="chevronRight" size={18} />
		</div>
	</a>
</section>

<section aria-labelledby="privacy">
	<h2 id="privacy" class="section-title">Privacy</h2>
	<div class="panel group">
		<div class="row">
			<span class="tile"><Icon name="eyeOff" size={18} /></span>
			<div class="text">
				<p class="label">Hide amounts</p>
				<p class="hint">
					Replaces every dollar figure with dots. Percentages, chart shapes and money in or out stay
					visible.
				</p>
			</div>
			<button
				type="button"
				class="switch"
				role="switch"
				aria-label="Hide amounts"
				aria-checked={privacy.hidden}
				onclick={toggleHidden}
			>
				<span></span>
			</button>
		</div>
	</div>
</section>

<section aria-labelledby="offline">
	<h2 id="offline" class="section-title">Offline data</h2>
	<div class="panel group">
		<div class="row top">
			<span class="tile"><Icon name="cloudOff" size={18} /></span>
			<div class="text">
				<p class="label">Saved on this device{saved !== null ? ` · ${saved} screens` : ''}</p>
				<p class="hint">
					So the app opens while your Mac is asleep, the last answer for each screen is saved in
					this browser and always shown with an "Offline" banner. If you lose this phone, its saved
					data is only as protected as the phone's lock screen.
				</p>
			</div>
		</div>
		{#if confirming}
			<div class="confirm" role="alertdialog" aria-labelledby="confirm-text">
				<p id="confirm-text">
					Remove saved data from this device? The app won't open offline until you visit each screen
					again.
				</p>
				<div class="buttons">
					<button type="button" class="danger" onclick={clear}>Remove</button>
					<button type="button" class="plain" onclick={() => (confirming = false)}>Cancel</button>
				</div>
			</div>
		{:else}
			<button type="button" class="danger-text" onclick={() => (confirming = true)}>
				Clear cached data
			</button>
		{/if}
		{#if message}<p class="hint done" role="status">{message}</p>{/if}
	</div>
</section>

<section aria-labelledby="about">
	<h2 id="about" class="section-title">About</h2>
	<div class="panel group">
		<div class="row top">
			<span class="tile"><Icon name="info" size={18} /></span>
			<p class="hint">
				Read-only. Nothing here can move money or change your data; actions happen in the CLI on
				your Mac. Reachable only on your Tailscale network.
			</p>
		</div>
	</div>
</section>

<style>
	.link {
		display: block;
		color: inherit;
		text-decoration: none;
	}
	.link .row {
		grid-template-columns: auto minmax(0, 1fr) auto auto;
	}
	.count {
		min-width: 22px;
		padding: 1px 7px;
		border-radius: 999px;
		background: var(--negative);
		color: #fff;
		font-size: var(--t-micro);
		font-weight: 650;
		text-align: center;
	}
	section {
		max-width: 640px;
	}
	.group {
		display: grid;
		gap: 14px;
	}
	.row {
		display: grid;
		grid-template-columns: auto minmax(0, 1fr) auto;
		align-items: center;
		gap: 14px;
	}
	.row.top {
		align-items: start;
	}
	.tile {
		display: grid;
		place-items: center;
		width: 36px;
		height: 36px;
		border-radius: 10px;
		background: var(--accent-soft);
		color: var(--accent);
	}
	.text {
		min-width: 0;
	}
	.label {
		margin: 0;
		font-weight: 550;
	}
	.hint {
		margin: 2px 0 0;
		color: var(--muted);
		font-size: var(--t-small);
		line-height: 1.5;
	}
	.done {
		margin: 0;
	}
	.switch {
		flex: none;
		position: relative;
		width: 51px;
		height: 31px;
		border: 0;
		border-radius: 999px;
		background: var(--surface-2);
		cursor: pointer;
		transition: background 0.2s var(--ease);
	}
	.switch span {
		position: absolute;
		top: 2px;
		left: 2px;
		width: 27px;
		height: 27px;
		border-radius: 50%;
		background: #fff;
		box-shadow: 0 2px 6px rgb(15 18 34 / 0.2);
		transition: transform 0.25s var(--ease);
	}
	.switch[aria-checked='true'] {
		background: var(--accent);
	}
	.switch[aria-checked='true'] span {
		transform: translateX(20px);
	}
	.danger-text {
		justify-self: start;
		min-height: 44px;
		padding: 0;
		border: 0;
		background: none;
		color: var(--negative);
		font-weight: 600;
		cursor: pointer;
	}
	.confirm {
		padding: 14px;
		border-radius: var(--radius-sm);
		background: var(--negative-soft);
	}
	.confirm p {
		margin: 0;
		font-size: var(--t-small);
		line-height: 1.5;
	}
	.buttons {
		display: flex;
		gap: 8px;
		margin-top: 10px;
	}
	.buttons button {
		min-height: 40px;
		padding: 0 16px;
		border: 0;
		border-radius: 999px;
		font-weight: 600;
		cursor: pointer;
	}
	.danger {
		background: var(--negative);
		color: #fff;
	}
	.plain {
		background: var(--surface);
	}
</style>
