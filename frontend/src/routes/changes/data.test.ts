import { describe, expect, it } from 'vitest';
import { splitWords, type Change, type Reason } from './data';

const reason = (effect: string, ...payees: string[]): Reason => ({
	kind: 'account',
	account: 'Assets:Checking',
	effect,
	payees,
	count: 1,
	query: ''
});

const money = (total: string, split: string[], ...reasons: Reason[]): Change['money'] => ({
	total,
	reasons,
	split
});

describe('a transaction split between several places', () => {
	it('says which way all of it went only if the total tells', () => {
		const parts = [
			reason('-4500', 'Payroll'),
			reason('3000', 'Payroll'),
			reason('2100', 'Payroll')
		];
		expect(splitWords(money('600', ['Payroll'], ...parts))).toBe(
			"Payroll was split between several places. All of its parts are listed, and together they're what came in here."
		);
		expect(splitWords(money('-600', ['Payroll'], ...parts))).toContain('what went out here');
		expect(splitWords(money('-900', ['Payroll'], ...parts, reason('-1500', 'Broker')))).toContain(
			'what came in or went out here'
		);
		expect(splitWords(money('600', [], ...parts))).toBeNull();
	});
});
