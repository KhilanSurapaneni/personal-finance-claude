<script lang="ts">
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import Freshness from '#lib/components/Freshness.svelte';
	import SetupGuide from '#lib/components/SetupGuide.svelte';
	import Icon, { type IconName } from '#lib/components/Icon.svelte';
	import { ApiError, getJson, type Health } from '#lib/api.ts';
	import { connection, reload } from '#lib/connection.svelte.ts';
	import { dateTime } from '#lib/dates.ts';
	import { privacy, toggleHidden } from '#lib/privacy.svelte.ts';
	import '../app.css';

	let { children } = $props();

	type Href = '/' | '/spending' | '/plan' | '/investments' | '/accounts';
	const tabs: { href: Href; label: string; title: string; icon: IconName }[] = [
		{ href: '/', label: 'Home', title: 'Overview', icon: 'home' },
		{ href: '/spending', label: 'Spending', title: 'Spending', icon: 'spending' },
		{ href: '/plan', label: 'Plan', title: 'Plan', icon: 'calendar' },
		{ href: '/investments', label: 'Invest', title: 'Investments', icon: 'investments' },
		{ href: '/accounts', label: 'Accounts', title: 'Accounts', icon: 'accounts' }
	];
	/** Pages reached from Settings (phone) or the sidebar foot (laptop), with a back arrow. */
	const secondary: { href: '/profile' | '/settings'; title: string; icon: IconName }[] = [
		{ href: '/profile', title: 'Profile', icon: 'profile' },
		{ href: '/settings', title: 'Settings', icon: 'settings' }
	];

	let health = $state<Health | null>(null);
	let problem = $state<string | null>(null);
	let spinning = $state(false);

	async function refresh(): Promise<void> {
		try {
			health = await getJson<Health>('/api/health');
			problem = null;
		} catch (e) {
			problem =
				e instanceof ApiError
					? (e as ApiError).message
					: 'Something went wrong loading the dashboard.';
		}
	}

	$effect(() => {
		void connection.tick; // re-run on reload()
		const started = Date.now();
		refresh().finally(() => {
			// Keep the spin visible long enough to read as "done".
			setTimeout(() => (spinning = false), Math.max(0, 600 - (Date.now() - started)));
		});
	});

	function refreshNow(): void {
		spinning = true;
		reload();
	}

	// Fresh data when the app is opened again after a while (no polling).
	const AWAY_MS = 60_000;
	$effect(() => {
		let hiddenAt = 0;
		const onVisibility = () => {
			if (document.visibilityState === 'hidden') hiddenAt = Date.now();
			else if (hiddenAt && Date.now() - hiddenAt > AWAY_MS) reload();
		};
		document.addEventListener('visibilitychange', onVisibility);
		return () => document.removeEventListener('visibilitychange', onVisibility);
	});

	// Pull down from the top of the page to refresh (the installed app has no browser reload).
	const PULL_PX = 80;
	let pull = $state(0);
	$effect(() => {
		let startY: number | null = null;
		const start = (e: TouchEvent) => {
			startY = window.scrollY <= 0 && e.touches.length === 1 ? e.touches[0]!.clientY : null;
		};
		const move = (e: TouchEvent) => {
			if (startY !== null) pull = Math.max(0, Math.min(120, e.touches[0]!.clientY - startY));
		};
		const end = () => {
			if (pull >= PULL_PX) refreshNow();
			startY = null;
			pull = 0;
		};
		window.addEventListener('touchstart', start, { passive: true });
		window.addEventListener('touchmove', move, { passive: true });
		window.addEventListener('touchend', end);
		return () => {
			window.removeEventListener('touchstart', start);
			window.removeEventListener('touchmove', move);
			window.removeEventListener('touchend', end);
		};
	});

	function active(href: string): boolean {
		const path = page.url.pathname;
		return href === '/' ? path === '/' : path.startsWith(href);
	}

	let onSecondary = $derived(secondary.find((p) => page.url.pathname.startsWith(p.href)));
	let onSettings = $derived(onSecondary !== undefined);
	let title = $derived(onSecondary?.title ?? tabs.find((t) => active(t.href))?.title ?? 'Finance');
	/** Fresh install (nothing synced yet): the data screens show the setup steps instead.
	 * Freshness notes still show once a bank is linked (e.g. it needs signing in again). */
	let settingUp = $derived(health?.setup && !health.setup.ready ? health.setup : null);
	let reviewCount = $derived(health?.to_review.facts ?? 0);
	let transferCount = $derived(health?.to_review.transfers ?? 0);
</script>

<div class="app">
	<aside class="sidebar" aria-label="Finance">
		<a class="brand" href={resolve('/')}>
			<span class="mark" aria-hidden="true"></span>
			Finance
			{#if health?.mode === 'demo'}<span class="badge">DEMO</span>{/if}
		</a>
		<nav aria-label="Sections">
			{#each tabs as tab (tab.href)}
				<a
					href={resolve(tab.href)}
					class:active={active(tab.href)}
					aria-current={active(tab.href) ? 'page' : undefined}
				>
					<Icon name={tab.icon} />
					{tab.title}
					{#if tab.href === '/plan' && transferCount}
						<span class="count" aria-label="{transferCount} transfers to review">
							{transferCount}
						</span>
					{/if}
				</a>
			{/each}
		</nav>
		<div class="side-foot">
			{#each secondary as p (p.href)}
				<a
					href={resolve(p.href)}
					class:active={onSecondary?.href === p.href}
					aria-current={onSecondary?.href === p.href ? 'page' : undefined}
				>
					<Icon name={p.icon} />
					{p.title}
					{#if p.href === '/profile' && health?.to_review.facts}
						<span class="count" aria-label="{health.to_review.facts} to review">
							{health.to_review.facts}
						</span>
					{/if}
				</a>
			{/each}
		</div>
	</aside>

	<div class="content">
		<header class="top">
			{#if onSettings}
				<a
					class="icon back"
					href={resolve(onSecondary?.href === '/profile' ? '/settings' : '/')}
					aria-label={onSecondary?.href === '/profile' ? 'Back to Settings' : 'Back to Overview'}
				>
					<Icon name="chevronLeft" size={22} />
				</a>
			{/if}
			<h1>{title}</h1>
			{#if health?.mode === 'demo'}<span class="badge phone-only">DEMO</span>{/if}
			<div class="actions">
				<button
					class="icon"
					type="button"
					onclick={toggleHidden}
					aria-pressed={privacy.hidden}
					aria-label={privacy.hidden ? 'Show amounts' : 'Hide amounts'}
					title={privacy.hidden ? 'Show amounts' : 'Hide amounts'}
				>
					<Icon name={privacy.hidden ? 'eyeOff' : 'eye'} />
				</button>
				<button
					class="icon"
					class:spinning
					type="button"
					onclick={refreshNow}
					aria-label="Refresh"
					title="Refresh"
				>
					<Icon name="refresh" />
				</button>
				{#if !onSettings}
					<a
						class="icon phone-only gear"
						href={resolve('/settings')}
						aria-label={reviewCount ? `Settings, ${reviewCount} to review` : 'Settings'}
						title="Settings"
					>
						<Icon name="settings" />
						{#if reviewCount}<span class="dot" aria-hidden="true"></span>{/if}
					</a>
				{/if}
			</div>
		</header>

		{#if pull > 0}
			<div class="pull" aria-hidden="true" style:height="{pull / 2}px">
				<span class:ready={pull >= PULL_PX} style:transform="rotate({pull * 3}deg)">
					<Icon name="refresh" size={18} />
				</span>
			</div>
		{/if}

		<main>
			{#if connection.offlineSavedAt}
				<p class="offline" role="status">
					<Icon name="cloudOff" size={18} />
					<span>
						<strong>Offline.</strong> Your Mac can't be reached, so this is saved data{health?.as_of
							? ` as of ${dateTime(health.as_of)}`
							: ''}{connection.offlineSavedAt !== 'unknown'
							? ` (saved ${dateTime(connection.offlineSavedAt)})`
							: ''}. It updates when the Mac is awake and on Tailscale.
					</span>
				</p>
			{/if}
			{#if problem}
				<p class="error" role="alert"><Icon name="alert" size={18} />{problem}</p>
			{:else if health && !onSettings && (!settingUp || settingUp.stage === 'first_sync')}
				<Freshness meta={health} open={page.url.pathname.startsWith('/accounts')} />
			{/if}
			{#key page.url.pathname}
				<div class="page enter">
					{#if settingUp && !onSettings}
						<SetupGuide setup={settingUp} path={page.url.pathname} />
					{:else}
						{@render children()}
					{/if}
				</div>
			{/key}
		</main>
	</div>

	<nav class="tabbar" aria-label="Sections">
		{#each tabs as tab (tab.href)}
			<a
				href={resolve(tab.href)}
				class:active={active(tab.href)}
				aria-current={active(tab.href) ? 'page' : undefined}
			>
				<Icon name={tab.icon} size={24} strokeWidth={active(tab.href) ? 2.1 : 1.75} />
				<span>{tab.label}</span>
				{#if tab.href === '/plan' && transferCount}
					<span class="dot tab-dot" aria-label="{transferCount} transfers to review"></span>
				{/if}
			</a>
		{/each}
	</nav>
</div>

<style>
	.app {
		min-height: 100dvh;
	}
	.content {
		max-width: 680px;
		margin: 0 auto;
		padding: 0 16px calc(92px + env(safe-area-inset-bottom));
	}

	/* Header: the page title is the screen's one large heading. */
	.top {
		position: sticky;
		top: 0;
		z-index: 5;
		display: flex;
		align-items: center;
		gap: 8px;
		margin: 0 -16px;
		padding: calc(10px + env(safe-area-inset-top)) 16px 10px;
		background: color-mix(in srgb, var(--bg) 88%, transparent);
		backdrop-filter: saturate(1.6) blur(16px);
		-webkit-backdrop-filter: saturate(1.6) blur(16px);
	}
	h1 {
		font-size: var(--t-title);
		font-weight: 700;
		letter-spacing: -0.03em;
		line-height: 1.1;
	}
	.actions {
		display: flex;
		gap: 4px;
		margin-left: auto;
	}
	.icon {
		display: grid;
		place-items: center;
		width: 44px;
		height: 44px;
		border: 0;
		border-radius: 50%;
		background: none;
		color: var(--fg-2);
		cursor: pointer;
		transition: background 0.2s var(--ease);
	}
	@media (hover: hover) {
		.icon:hover {
			background: var(--surface-2);
		}
	}
	.icon[aria-pressed='true'] {
		color: var(--accent);
		background: var(--accent-soft);
	}
	.back {
		margin-left: -10px;
		color: var(--fg);
	}
	.gear {
		position: relative;
	}
	.dot {
		position: absolute;
		top: 9px;
		right: 9px;
		width: 9px;
		height: 9px;
		border: 2px solid var(--bg);
		border-radius: 50%;
		background: var(--negative);
	}
	.tab-dot {
		top: 4px;
		right: calc(50% - 18px);
	}
	.count {
		margin-left: auto;
		min-width: 22px;
		padding: 1px 7px;
		border-radius: 999px;
		background: var(--negative);
		color: #fff;
		font-size: var(--t-micro);
		font-weight: 650;
		text-align: center;
	}
	@media (prefers-reduced-motion: no-preference) {
		.spinning :global(svg) {
			animation: spin 0.8s linear infinite;
		}
	}
	@keyframes spin {
		to {
			transform: rotate(360deg);
		}
	}
	.badge {
		padding: 2px 8px;
		border-radius: 999px;
		background: var(--accent);
		color: var(--on-accent);
		font-size: var(--t-micro);
		font-weight: 650;
		letter-spacing: 0.02em;
	}

	main {
		display: grid;
		grid-template-columns: minmax(0, 1fr);
		gap: 16px;
		padding-top: 4px;
	}
	.page {
		display: grid;
		grid-template-columns: minmax(0, 1fr);
		gap: 28px;
	}
	.offline,
	.error {
		display: flex;
		gap: 10px;
		align-items: flex-start;
		margin: 0;
		padding: 12px 14px;
		border-radius: var(--radius-sm);
		background: var(--notice-soft);
		color: var(--notice);
		font-size: var(--t-small);
		line-height: 1.5;
	}
	.error {
		background: var(--negative-soft);
		color: var(--negative);
	}
	.pull {
		display: grid;
		place-items: center;
		overflow: hidden;
		color: var(--muted);
	}
	.pull .ready {
		color: var(--accent);
	}

	/* Phone tab bar: icon over label, tinted when active. */
	.tabbar {
		position: fixed;
		inset: auto 0 0 0;
		z-index: 10;
		display: grid;
		grid-template-columns: repeat(5, 1fr);
		padding: 6px 8px env(safe-area-inset-bottom);
		background: var(--surface);
		box-shadow: 0 -1px 0 var(--hairline);
	}
	.tabbar a {
		position: relative;
		display: grid;
		justify-items: center;
		gap: 3px;
		min-height: 52px;
		padding: 5px 2px 6px;
		color: var(--muted);
		font-size: 0.6875rem;
		font-weight: 550;
		text-decoration: none;
		transition: color 0.2s var(--ease);
	}
	.tabbar a.active {
		color: var(--accent);
		font-weight: 650;
	}

	.sidebar {
		display: none;
	}

	@media (min-width: 1024px) {
		.app {
			display: grid;
			grid-template-columns: 248px minmax(0, 1fr);
		}
		.tabbar,
		.phone-only {
			display: none;
		}
		.sidebar {
			position: sticky;
			top: 0;
			display: flex;
			flex-direction: column;
			gap: 28px;
			height: 100dvh;
			padding: 28px 16px 20px;
			border-right: 1px solid var(--hairline);
			background: var(--surface);
		}
		.brand {
			display: flex;
			align-items: center;
			gap: 10px;
			padding: 0 10px;
			color: var(--fg);
			font-size: 1.125rem;
			font-weight: 700;
			letter-spacing: -0.02em;
			text-decoration: none;
		}
		.mark {
			width: 26px;
			height: 26px;
			border-radius: 8px;
			background:
				radial-gradient(circle at 30% 30%, var(--accent-2), transparent 60%), var(--accent);
		}
		.sidebar nav,
		.side-foot {
			display: grid;
			gap: 2px;
		}
		.side-foot {
			margin-top: auto;
		}
		.sidebar a {
			display: flex;
			align-items: center;
			gap: 12px;
			min-height: 42px;
			padding: 0 12px;
			border: 0;
			border-radius: 12px;
			background: none;
			color: var(--fg-2);
			font-weight: 550;
			text-align: left;
			text-decoration: none;
			cursor: pointer;
			transition:
				background 0.2s var(--ease),
				color 0.2s var(--ease);
		}
		.sidebar a:hover {
			background: var(--surface-2);
		}
		.sidebar a.active {
			background: var(--accent-soft);
			color: var(--accent);
		}
		.sidebar .brand,
		.sidebar .brand:hover {
			background: none;
		}
		.content {
			max-width: 1160px;
			width: 100%;
			padding: 0 40px 48px;
		}
		.top {
			margin: 0 -40px;
			padding: 28px 40px 14px;
		}
		h1 {
			font-size: 2rem;
		}
	}
</style>
