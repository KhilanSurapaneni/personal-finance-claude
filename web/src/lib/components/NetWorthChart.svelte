<script lang="ts">
	import type { NetWorthPoint } from '#lib/api.ts';
	import { nearestIndex, scaleSeries, smoothPath } from '#lib/chart.ts';
	import { longDate, shortDate } from '#lib/dates.ts';

	interface Props {
		points: NetWorthPoint[];
		/** Called with the point under the finger or pointer, and null on release. */
		onscrub?: (point: NetWorthPoint | null) => void;
		/** Below this many points the chart shows a "building" state instead of a curve. */
		minPoints?: number;
	}
	let { points, onscrub, minPoints = 7 }: Props = $props();

	const box = { width: 600, height: 200, pad: 6 };
	let scaled = $derived(
		scaleSeries(
			points.map((p) => p.net_worth_cents),
			box
		)
	);
	let curve = $derived(smoothPath(scaled.xy));
	let area = $derived(
		scaled.xy.length
			? `${curve} L${scaled.xy[scaled.xy.length - 1]!.x.toFixed(1)} ${box.height} L${scaled.xy[0]!.x.toFixed(1)} ${box.height} Z`
			: ''
	);
	let down = $derived(
		points.length > 1 && points[points.length - 1]!.net_worth_cents < points[0]!.net_worth_cents
	);
	let selected = $state<number | null>(null);
	let marker = $derived(scaled.xy[selected ?? scaled.xy.length - 1]);
	const gradientId = `nw-fill-${Math.random().toString(36).slice(2, 8)}`;

	function pick(event: PointerEvent): void {
		const el = event.currentTarget as HTMLElement;
		const rect = el.getBoundingClientRect();
		const x = ((event.clientX - rect.left) / rect.width) * box.width;
		selected = nearestIndex(scaled.xy, x);
		onscrub?.(points[selected] ?? null);
	}

	function release(): void {
		selected = null;
		onscrub?.(null);
	}

	function key(event: KeyboardEvent): void {
		if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
		event.preventDefault();
		const last = points.length - 1;
		const from = selected ?? last;
		selected = Math.max(0, Math.min(last, from + (event.key === 'ArrowLeft' ? -1 : 1)));
		onscrub?.(points[selected] ?? null);
	}
</script>

{#if points.length === 0}
	<p class="building">Your balance history starts with the first sync.</p>
{:else if points.length < minPoints}
	<div class="building">
		<svg viewBox="0 0 600 24" preserveAspectRatio="none" aria-hidden="true">
			<line x1="0" y1="12" x2="600" y2="12" />
		</svg>
		<span class="dot-now" aria-hidden="true"></span>
		<p>
			Your trend starts building: {points.length}
			{points.length === 1 ? 'day' : 'days'} of history since {longDate(points[0]!.date)}.
		</p>
	</div>
{:else}
	<div
		class="chart"
		class:down
		role="slider"
		tabindex="0"
		aria-label="Net worth by day, {longDate(points[0]!.date)} to {longDate(
			points[points.length - 1]!.date
		)}"
		aria-valuemin={0}
		aria-valuemax={points.length - 1}
		aria-valuenow={selected ?? points.length - 1}
		aria-valuetext={longDate(points[selected ?? points.length - 1]!.date)}
		onpointermove={pick}
		onpointerdown={pick}
		onpointerleave={release}
		onpointerup={(e) => e.pointerType !== 'mouse' && release()}
		onkeydown={key}
		onblur={release}
	>
		<svg viewBox="0 0 {box.width} {box.height}" preserveAspectRatio="none" aria-hidden="true">
			<defs>
				<linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
					<stop offset="0" class="stop-top" />
					<stop offset="1" class="stop-bottom" />
				</linearGradient>
			</defs>
			<path class="area" d={area} fill="url(#{gradientId})" />
			<path class="line" d={curve} />
		</svg>
		{#if marker}
			{#if selected !== null}
				<span class="cursor" style:left="{(marker.x / box.width) * 100}%" aria-hidden="true"></span>
			{/if}
			<span
				class="marker"
				style:left="{(marker.x / box.width) * 100}%"
				style:top="{(marker.y / box.height) * 100}%"
				aria-hidden="true"
			></span>
		{/if}
	</div>
	<div class="axis" aria-hidden="true">
		<span>{shortDate(points[0]!.date)}</span>
		<span>{shortDate(points[points.length - 1]!.date)}</span>
	</div>
{/if}

<style>
	.chart {
		--line: var(--accent);
		position: relative;
		height: 170px;
		margin: 0 -4px;
		touch-action: pan-y;
		cursor: crosshair;
	}
	.chart.down {
		--line: var(--negative);
	}
	.chart:focus-visible {
		outline-offset: 6px;
	}
	svg {
		display: block;
		width: 100%;
		height: 100%;
		overflow: visible;
	}
	@media (prefers-reduced-motion: no-preference) {
		.chart svg {
			animation: draw 1.1s var(--ease) both;
		}
	}
	@keyframes draw {
		from {
			clip-path: inset(0 100% 0 0);
		}
		to {
			clip-path: inset(0 0 0 0);
		}
	}
	.line {
		fill: none;
		stroke: var(--line);
		stroke-width: 2.5;
		stroke-linecap: round;
		stroke-linejoin: round;
		vector-effect: non-scaling-stroke;
	}
	.stop-top {
		stop-color: var(--line);
		stop-opacity: 0.28;
	}
	.stop-bottom {
		stop-color: var(--line);
		stop-opacity: 0;
	}
	.cursor {
		position: absolute;
		top: 0;
		bottom: 0;
		width: 1px;
		background: var(--hairline);
		pointer-events: none;
	}
	.marker {
		position: absolute;
		width: 12px;
		height: 12px;
		margin: -6px 0 0 -6px;
		border: 2.5px solid var(--surface);
		border-radius: 50%;
		background: var(--line);
		box-shadow: 0 0 0 4px color-mix(in srgb, var(--line) 22%, transparent);
		pointer-events: none;
	}
	.axis {
		display: flex;
		justify-content: space-between;
		margin-top: 8px;
		color: var(--muted);
		font-size: var(--t-micro);
		font-variant-numeric: tabular-nums;
	}
	.building {
		position: relative;
		margin: 4px 0 0;
		color: var(--muted);
		font-size: var(--t-small);
	}
	.building svg {
		height: 24px;
	}
	.building line {
		stroke: var(--hairline);
		stroke-width: 2;
		stroke-dasharray: 2 6;
		stroke-linecap: round;
		vector-effect: non-scaling-stroke;
	}
	.dot-now {
		position: absolute;
		top: 6px;
		right: 0;
		width: 12px;
		height: 12px;
		border: 2.5px solid var(--surface);
		border-radius: 50%;
		background: var(--accent);
		box-shadow: 0 0 0 4px var(--accent-soft);
	}
	.building p {
		margin: 8px 0 0;
	}
	@media (min-width: 1024px) {
		.chart {
			height: 230px;
		}
	}
</style>
