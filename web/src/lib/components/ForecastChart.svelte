<script lang="ts">
	import type { CashPoint } from '#lib/api.ts';
	import { nearestIndex, scaleSeries, smoothPath, yOf } from '#lib/chart.ts';
	import { longDate, shortDate } from '#lib/dates.ts';

	interface Props {
		points: CashPoint[];
		/** The safety floor in cents, drawn as a dashed line. */
		floor: number;
		/** Called with the point under the finger or pointer, and null on release. */
		onscrub?: (point: CashPoint | null) => void;
	}
	let { points, floor, onscrub }: Props = $props();

	const box = { width: 600, height: 180, pad: 8 };
	let values = $derived(points.map((p) => p.cash_cents));
	let scaled = $derived(scaleSeries(values, box, [floor, 0]));
	let curve = $derived(smoothPath(scaled.xy));
	let floorY = $derived(yOf(floor, scaled, box));
	let zeroY = $derived(yOf(0, scaled, box));
	let lowIndex = $derived(values.indexOf(Math.min(...values)));
	let below = $derived(values.some((v) => v < floor));
	let selected = $state<number | null>(null);
	let marker = $derived(selected === null ? null : scaled.xy[selected]);
	let low = $derived(scaled.xy[lowIndex]);

	function pick(event: PointerEvent): void {
		const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
		selected = nearestIndex(scaled.xy, ((event.clientX - rect.left) / rect.width) * box.width);
		onscrub?.(points[selected] ?? null);
	}

	function release(): void {
		selected = null;
		onscrub?.(null);
	}

	function key(event: KeyboardEvent): void {
		if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
		event.preventDefault();
		const from = selected ?? 0;
		selected = Math.max(
			0,
			Math.min(points.length - 1, from + (event.key === 'ArrowLeft' ? -1 : 1))
		);
		onscrub?.(points[selected] ?? null);
	}
</script>

{#if points.length > 1}
	<div
		class="chart"
		class:below
		role="slider"
		tabindex="0"
		aria-label="Projected cash by day, {longDate(points[0]!.date)} to {longDate(
			points[points.length - 1]!.date
		)}"
		aria-valuemin={0}
		aria-valuemax={points.length - 1}
		aria-valuenow={selected ?? 0}
		aria-valuetext={longDate(points[selected ?? 0]!.date)}
		onpointermove={pick}
		onpointerdown={pick}
		onpointerleave={release}
		onpointerup={(e) => e.pointerType !== 'mouse' && release()}
		onkeydown={key}
		onblur={release}
	>
		<svg viewBox="0 0 {box.width} {box.height}" preserveAspectRatio="none" aria-hidden="true">
			{#if scaled.min < 0}
				<line class="zero" x1="0" x2={box.width} y1={zeroY} y2={zeroY} />
			{/if}
			<line class="floor" x1="0" x2={box.width} y1={floorY} y2={floorY} />
			<path class="line" d={curve} />
		</svg>
		<span class="floor-label" style:top="{(floorY / box.height) * 100}%">Floor</span>
		{#if low}
			<span
				class="low"
				style:left="{(low.x / box.width) * 100}%"
				style:top="{(low.y / box.height) * 100}%"
				aria-hidden="true"
			></span>
		{/if}
		{#if marker}
			<span class="cursor" style:left="{(marker.x / box.width) * 100}%" aria-hidden="true"></span>
			<span
				class="marker"
				style:left="{(marker.x / box.width) * 100}%"
				style:top="{(marker.y / box.height) * 100}%"
				aria-hidden="true"
			></span>
		{/if}
	</div>
	<div class="axis" aria-hidden="true">
		<span>Today</span>
		<span>{shortDate(points[points.length - 1]!.date)}</span>
	</div>
{/if}

<style>
	.chart {
		--line: var(--accent);
		position: relative;
		height: 160px;
		margin: 0 -4px;
		touch-action: pan-y;
		cursor: crosshair;
	}
	.chart.below {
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
	.line {
		fill: none;
		stroke: var(--line);
		stroke-width: 2.5;
		stroke-linecap: round;
		stroke-linejoin: round;
		vector-effect: non-scaling-stroke;
	}
	.floor {
		stroke: var(--notice);
		stroke-width: 1.5;
		stroke-dasharray: 5 5;
		vector-effect: non-scaling-stroke;
	}
	.zero {
		stroke: var(--hairline);
		stroke-width: 1;
		vector-effect: non-scaling-stroke;
	}
	.floor-label {
		position: absolute;
		right: 4px;
		transform: translateY(-120%);
		color: var(--notice);
		font-size: var(--t-micro);
		font-weight: 600;
		pointer-events: none;
	}
	.low,
	.marker {
		position: absolute;
		width: 10px;
		height: 10px;
		margin: -5px 0 0 -5px;
		border: 2px solid var(--surface);
		border-radius: 50%;
		background: var(--line);
		pointer-events: none;
	}
	.marker {
		width: 12px;
		height: 12px;
		margin: -6px 0 0 -6px;
		box-shadow: 0 0 0 4px color-mix(in srgb, var(--line) 22%, transparent);
	}
	.cursor {
		position: absolute;
		top: 0;
		bottom: 0;
		width: 1px;
		background: var(--hairline);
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
</style>
