import { describe, expect, it } from 'vitest';
import { splitWords } from './data';

const money = (...split: string[]) => ({ total: '600', reasons: [], split });

describe('a transaction split between several places', () => {
	it('is named with its payee, and nothing is said without one', () => {
		expect(splitWords(money('Payroll'))).toBe(
			'Payroll was split between several places. All of its parts are listed, and together they add up to what it changed here.'
		);
		expect(splitWords(money('Payroll', 'Landlord'))).toBe(
			'Payroll and Landlord were split between several places. All of their parts are listed, and together they add up to what they changed here.'
		);
		expect(splitWords(money())).toBeNull();
	});
});
