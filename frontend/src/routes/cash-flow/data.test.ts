import { describe, expect, it } from 'vitest';
import { periodAddress, periodAfter, periodAround, periodTitle, switchTo } from './data';

describe('the period', () => {
	it('is the whole month, quarter or year that a day is in', () => {
		expect(periodAround('month', '2028-02-10')).toMatchObject({
			from: '2028-02-01',
			to: '2028-02-29'
		});
		expect(periodAround('quarter', '2026-12-26')).toMatchObject({
			from: '2026-10-01',
			to: '2026-12-31'
		});
		expect(periodAround('year', '2026-06-30')).toMatchObject({
			from: '2026-01-01',
			to: '2026-12-31'
		});
	});

	it('goes to the one before and after, over the end of a year', () => {
		const quarter = periodAround('quarter', '2026-11-05');
		expect(periodAddress(periodAfter(quarter, 1))).toBe('/cash-flow?quarter=2027-Q1');
		expect(periodAddress(periodAfter(quarter, -1))).toBe('/cash-flow?quarter=2026-Q3');
		const days = { kind: 'days' as const, from: '2026-12-28', to: '2027-01-03' };
		expect(periodAfter(days, -1)).toEqual({ kind: 'days', from: '2026-12-21', to: '2026-12-27' });
	});

	it('stays around what was shown when its kind changes', () => {
		const year = periodAround('year', '2026-01-01');
		expect(periodTitle(switchTo('month', year, '2026-08-08'))).toBe('August 2026');
		expect(periodTitle(switchTo('quarter', year, '2027-02-02'))).toBe('October to December 2026');
	});
});
