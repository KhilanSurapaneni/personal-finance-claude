/**
 * Geometry for the small SVG line charts (no chart library: one line and an
 * area need ~50 lines, and SVG picks up the theme's CSS colors directly).
 * Values are integer cents; only positions are floats.
 */

export interface Box {
	width: number;
	height: number;
	/** Inner padding so the line and its end dots aren't clipped. */
	pad: number;
}

export interface Scaled {
	/** SVG path for the line ("M x y L x y …"); empty when there are no points. */
	line: string;
	/** Closed path for the shaded area under the line. */
	area: string;
	/** Screen position of each point, same order as the input. */
	xy: { x: number; y: number }[];
	min: number;
	max: number;
}

/**
 * Scale a series of values (oldest first) into the box. Flat series sit in the
 * middle. `include` widens the range so reference lines (a floor, zero) fit.
 */
export function scaleSeries(values: number[], box: Box, include: number[] = []): Scaled {
	const { width, height, pad } = box;
	if (!values.length) return { line: '', area: '', xy: [], min: 0, max: 0 };
	const min = Math.min(...values, ...include);
	const max = Math.max(...values, ...include);
	const span = max - min;
	const innerW = width - 2 * pad;
	const innerH = height - 2 * pad;
	const xy = values.map((v, i) => ({
		x: pad + (values.length === 1 ? innerW / 2 : (i * innerW) / (values.length - 1)),
		y: pad + (span === 0 ? innerH / 2 : ((max - v) * innerH) / span)
	}));
	const fmt = (n: number) => n.toFixed(1);
	const line = xy.map((p, i) => `${i ? 'L' : 'M'}${fmt(p.x)} ${fmt(p.y)}`).join(' ');
	const first = xy[0]!;
	const last = xy[xy.length - 1]!;
	const area = `${line} L${fmt(last.x)} ${height - pad} L${fmt(first.x)} ${height - pad} Z`;
	return { line, area, xy, min, max };
}

/** Index of the point closest to an x position (for tap/hover readouts). */
export function nearestIndex(xy: { x: number }[], x: number): number {
	let best = 0;
	for (let i = 1; i < xy.length; i++) {
		if (Math.abs(xy[i]!.x - x) < Math.abs(xy[best]!.x - x)) best = i;
	}
	return best;
}

/**
 * A smooth curve through the points (monotone cubic, so it never overshoots
 * above a high or below a low: a smooth line must not invent a balance).
 */
export function smoothPath(xy: { x: number; y: number }[]): string {
	const n = xy.length;
	if (n === 0) return '';
	const fmt = (v: number) => v.toFixed(1);
	if (n < 3) return xy.map((p, i) => `${i ? 'L' : 'M'}${fmt(p.x)} ${fmt(p.y)}`).join(' ');
	const dx: number[] = [];
	const slope: number[] = [];
	for (let i = 0; i < n - 1; i++) {
		dx.push(xy[i + 1]!.x - xy[i]!.x);
		slope.push((xy[i + 1]!.y - xy[i]!.y) / (dx[i] || 1));
	}
	const m: number[] = [slope[0]!];
	for (let i = 1; i < n - 1; i++) {
		const a = slope[i - 1]!;
		const b = slope[i]!;
		m.push(
			a * b <= 0
				? 0
				: (3 * (dx[i - 1]! + dx[i]!)) /
						((2 * dx[i]! + dx[i - 1]!) / a + (dx[i]! + 2 * dx[i - 1]!) / b)
		);
	}
	m.push(slope[n - 2]!);
	let d = `M${fmt(xy[0]!.x)} ${fmt(xy[0]!.y)}`;
	for (let i = 0; i < n - 1; i++) {
		const p = xy[i]!;
		const q = xy[i + 1]!;
		const h = dx[i]! / 3;
		d += ` C${fmt(p.x + h)} ${fmt(p.y + m[i]! * h)} ${fmt(q.x - h)} ${fmt(q.y - m[i + 1]! * h)} ${fmt(q.x)} ${fmt(q.y)}`;
	}
	return d;
}

/** Vertical position of `value` in a box scaled by `scaleSeries` (for reference lines). */
export function yOf(value: number, scaled: Pick<Scaled, 'min' | 'max'>, box: Box): number {
	const span = scaled.max - scaled.min;
	const innerH = box.height - 2 * box.pad;
	return box.pad + (span === 0 ? innerH / 2 : ((scaled.max - value) * innerH) / span);
}
