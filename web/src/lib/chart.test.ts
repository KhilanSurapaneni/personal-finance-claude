import { describe, expect, it } from 'vitest';
import { nearestIndex, scaleSeries, smoothPath, yOf } from './chart.ts';

const box = { width: 100, height: 50, pad: 5 };

describe('scaleSeries', () => {
	it('maps the lowest value to the bottom and the highest to the top', () => {
		const s = scaleSeries([100, 300, 200], box);
		expect(s.xy).toEqual([
			{ x: 5, y: 45 },
			{ x: 50, y: 5 },
			{ x: 95, y: 25 }
		]);
		expect(s.line).toBe('M5.0 45.0 L50.0 5.0 L95.0 25.0');
		expect(s.area.endsWith('L95.0 45 L5.0 45 Z')).toBe(true);
		expect([s.min, s.max]).toEqual([100, 300]);
	});
	it('centres a single point and a flat series', () => {
		expect(scaleSeries([7], box).xy).toEqual([{ x: 50, y: 25 }]);
		expect(scaleSeries([7, 7], box).xy.map((p) => p.y)).toEqual([25, 25]);
	});
	it('handles no data', () => {
		expect(scaleSeries([], box)).toMatchObject({ line: '', area: '', xy: [] });
	});
});

describe('nearestIndex', () => {
	it('finds the closest point by x', () => {
		const xy = [{ x: 0 }, { x: 10 }, { x: 20 }];
		expect(nearestIndex(xy, 14)).toBe(1);
		expect(nearestIndex(xy, 16)).toBe(2);
		expect(nearestIndex(xy, -5)).toBe(0);
	});
});

describe('smoothPath', () => {
	it('starts and ends on the points and keeps a flat run flat', () => {
		const xy = [
			{ x: 0, y: 10 },
			{ x: 10, y: 10 },
			{ x: 20, y: 0 }
		];
		const d = smoothPath(xy);
		expect(d.startsWith('M0.0 10.0 C')).toBe(true);
		expect(d.endsWith('20.0 0.0')).toBe(true);
		// The first segment is flat (no overshoot): both control points stay at y=10.
		expect(d.split(' C')[1]!.split(' ').slice(0, 4)).toEqual(['3.3', '10.0', '6.7', '10.0']);
	});
	it('falls back to straight lines for one or two points', () => {
		expect(smoothPath([{ x: 1, y: 2 }])).toBe('M1.0 2.0');
		expect(smoothPath([])).toBe('');
	});
});

describe('reference lines', () => {
	const box = { width: 100, height: 100, pad: 0 };
	it('widens the range to include them and places them on the same scale', () => {
		const s = scaleSeries([500, 1000], box, [0]);
		expect(s.min).toBe(0);
		expect(s.max).toBe(1000);
		expect(yOf(0, s, box)).toBe(100);
		expect(yOf(500, s, box)).toBe(s.xy[0]!.y);
	});
	it('puts a flat range in the middle', () => {
		expect(yOf(5, { min: 5, max: 5 }, box)).toBe(50);
	});
});
