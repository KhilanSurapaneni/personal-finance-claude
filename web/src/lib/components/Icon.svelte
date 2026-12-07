<script lang="ts" module>
	/**
	 * One drawn icon set: 24px grid, round 1.75 strokes, no fills. Authored
	 * here so nothing is fetched (CSP) and every icon shares one weight.
	 */
	export const ICONS = {
		home: 'M3.5 10.5 12 4l8.5 6.5M5.5 9v10.5h13V9M9.5 19.5v-5.5h5v5.5',
		spending: 'M12 3.5a8.5 8.5 0 1 0 8.5 8.5H12z M15 3.9A8.5 8.5 0 0 1 20.1 9H15z',
		investments: 'M3.5 17.5 9 12l4 4 7.5-8 M15 8h5.5v5.5',
		accounts: 'M3.5 9.5 12 4.5l8.5 5M5.5 10v7.5M10 10v7.5M14 10v7.5M18.5 10v7.5M3.5 20h17',
		profile:
			'M12 12.5a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4.5 20.5c.8-3.6 3.8-5.5 7.5-5.5s6.7 1.9 7.5 5.5',
		settings:
			'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 13.5l1.6 1.2-2 3.4-1.9-.7a7 7 0 0 1-2 1.2l-.3 2h-3.9l-.3-2a7 7 0 0 1-2-1.2l-1.9.7-2-3.4 1.6-1.2a7 7 0 0 1 0-3l-1.6-1.2 2-3.4 1.9.7a7 7 0 0 1 2-1.2l.3-2h3.9l.3 2a7 7 0 0 1 2 1.2l1.9-.7 2 3.4-1.6 1.2a7 7 0 0 1 0 3z',
		refresh: 'M19.5 12a7.5 7.5 0 1 1-2.2-5.3M19.5 4.5v4h-4',
		eye: 'M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12zM12 14.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z',
		eyeOff:
			'M4 4l16 16M10.2 6a9.6 9.6 0 0 1 1.8-.5c6 0 9.5 6.5 9.5 6.5a16 16 0 0 1-2.6 3.4M6.6 7.4A16 16 0 0 0 2.5 12S6 18.5 12 18.5a9 9 0 0 0 4.2-1M10.2 10.2a2.5 2.5 0 0 0 3.6 3.6',
		chevronRight: 'M9.5 5.5 16 12l-6.5 6.5',
		chevronLeft: 'M14.5 5.5 8 12l6.5 6.5',
		chevronDown: 'M5.5 9.5 12 16l6.5-6.5',
		arrowUp: 'M12 19V5M6 11l6-6 6 6',
		arrowDown: 'M12 5v14M6 13l6 6 6-6',
		search: 'M10.5 17.5a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM15.5 15.5 20.5 20.5',
		info: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5.5M12 7.5v.5',
		clock: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3.5 2',
		cloudOff:
			'M4 4l16 16M7 18.5h9.5M19.6 16.4A4 4 0 0 0 17 9.5a5.5 5.5 0 0 0-8.3-3.3M5.7 8.5A4.5 4.5 0 0 0 7 18.5',
		copy: 'M9 9h10.5v10.5H9zM15 9V4.5H4.5V15H9',
		check: 'M5 12.5l4.5 4.5L19 7.5',
		sparkle:
			'M12 3.5l1.8 5.2 5.2 1.8-5.2 1.8L12 17.5l-1.8-5.2L5 10.5l5.2-1.8zM18.5 16l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7z',
		alert: 'M12 4 2.8 19.5h18.4zM12 10v4.5M12 17v.5',
		repeat:
			'M4.5 11V9.5a3 3 0 0 1 3-3h12M16.5 3.5l3 3-3 3M19.5 13v1.5a3 3 0 0 1-3 3h-12M7.5 20.5l-3-3 3-3',
		calendar: 'M4.5 6.5h15v13h-15zM4.5 10.5h15M8.5 4v4M15.5 4v4',
		// Categories
		food: 'M7 3.5v17M4.5 3.5v5a2.5 2.5 0 0 0 5 0v-5M17 20.5v-17c-2.2 1-3.5 3.5-3.5 6.5v4H17',
		bag: 'M5 8h14l-1 12.5H6zM9 10.5V7a3 3 0 0 1 6 0v3.5',
		car: 'M4 16.5V12l2-5h12l2 5v4.5zM4 12h16M6.5 16.5v2M17.5 16.5v2M7.5 14.2h.5M16 14.2h.5',
		plane:
			'M10.5 13.5 4 11l1.5-1.5 7 1 3.8-3.8a1.8 1.8 0 0 1 2.5 2.5L15 13l1 7-1.5 1.5-2.5-6.5-3 3v2.5L7.5 22 6 18 2 16.5l1.5-1.5H6z',
		house: 'M4 11 12 4.5 20 11M6 9.5v10h12v-10M10 19.5V14h4v5.5',
		bolt: 'M13 3 5.5 13.5H12L11 21l7.5-10.5H12z',
		ticket:
			'M3.5 8a2 2 0 0 0 0 4 2 2 0 0 1 0 4v2.5h17V16a2 2 0 0 1 0-4 2 2 0 0 0 0-4V5.5h-17zM14 6v2M14 11v2M14 16v2',
		heart: 'M12 20s-8-4.8-8-10.5A4.5 4.5 0 0 1 12 7a4.5 4.5 0 0 1 8 2.5C20 15.2 12 20 12 20z',
		care: 'M12 3.5c2.5 3 5 6 5 9.5a5 5 0 0 1-10 0c0-3.5 2.5-6.5 5-9.5z',
		wrench: 'M14.5 6.5a4 4 0 0 0 5 5L12 19a2.1 2.1 0 0 1-3-3l7.5-7.5a4 4 0 0 1-2-2z',
		loan: 'M3.5 7h17v10h-17zM12 14.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5zM6.5 10v4M17.5 10v4',
		receipt: 'M6 3.5h12v17l-2-1.5-2 1.5-2-1.5-2 1.5-2-1.5-2 1.5zM9 8h6M9 11.5h6M9 15h3',
		landmark: 'M3.5 9.5 12 5l8.5 4.5zM5.5 10v7M9.5 10v7M14.5 10v7M18.5 10v7M3.5 20h17',
		sendOut: 'M7 17 17 7M9 7h8v8',
		receiveIn: 'M17 7 7 17M15 17H7V9',
		wallet:
			'M4 7.5h14.5a1.5 1.5 0 0 1 1.5 1.5v9a1.5 1.5 0 0 1-1.5 1.5H5.5A1.5 1.5 0 0 1 4 18V6.5A1.5 1.5 0 0 1 5.5 5H17M16 13.5h.5',
		dots: 'M6 12h.5M12 12h.5M18 12h.5',
		chart: 'M4 4.5v15h16M8 15l3.5-4 3 2.5L19 8'
	} as const;
	export type IconName = keyof typeof ICONS;
</script>

<script lang="ts">
	interface Props {
		name: IconName;
		size?: number;
		strokeWidth?: number;
		label?: string;
	}
	let { name, size = 20, strokeWidth = 1.75, label }: Props = $props();
</script>

<svg
	class="icon"
	viewBox="0 0 24 24"
	width={size}
	height={size}
	stroke-width={strokeWidth}
	role={label ? 'img' : undefined}
	aria-label={label}
	aria-hidden={label ? undefined : 'true'}
>
	<path d={ICONS[name]} />
</svg>

<style>
	.icon {
		flex: none;
		display: block;
		fill: none;
		stroke: currentColor;
		stroke-linecap: round;
		stroke-linejoin: round;
	}
</style>
