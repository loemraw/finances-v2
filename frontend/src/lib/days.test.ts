import { describe, expect, it } from 'vitest';
import { addDays, daysBetween, isDay, monthsBefore } from './days';

describe('days', () => {
	it('counts over the end of a month, a year and a change of clocks', () => {
		expect(addDays('2026-12-31', 1)).toBe('2027-01-01');
		expect(addDays('2028-03-01', -1)).toBe('2028-02-29');
		expect(addDays('2026-03-07', 2)).toBe('2026-03-09');
		expect(daysBetween('2026-02-28', '2026-11-28')).toBe(273);
	});

	it('takes the last day of a shorter month', () => {
		expect(monthsBefore('2026-03-31', 1)).toBe('2026-02-28');
		expect(monthsBefore('2028-02-29', 12)).toBe('2027-02-28');
		expect(monthsBefore('2026-01-15', 3)).toBe('2025-10-15');
		expect(monthsBefore('2026-10-01', -3)).toBe('2027-01-01');
	});

	it('knows a day that there is', () => {
		expect(['2026-12-24', '2026-02-30', '2026-13-01', '2026-1-1', 'soon'].map(isDay)).toEqual([
			true,
			false,
			false,
			false,
			false
		]);
	});
});
