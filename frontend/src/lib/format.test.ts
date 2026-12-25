import { describe, expect, it } from 'vitest';
import { formatMoney, formatQuantity } from './format';

describe('formatMoney', () => {
	it.each([
		['-450', 'USD', '−$450.00'],
		['1234.5', 'XAU2', '1,234.50 XAU2'],
		['1234.5', null, '1,234.50'],
		['0', 'USD', '$0.00'],
		['1234.567', 'USD', '$1,234.57'],
		['-0.996', 'USD', '−$1.00'],
		['1234.6', 'JPY', '¥1,235'],
		['-1234.5', 'XAU2', '−1,234.50 XAU2'],
		// Three letters look like a currency, but this isn't one.
		['1234.5', 'VTI', '1,234.50 VTI']
	])('writes %s in %s as %s', (amount, code, expected) => {
		expect(formatMoney(amount, code)).toBe(expected);
	});

	it('keeps the cents of an amount too large for a float', () => {
		expect(formatMoney('-12345678901234567890.12', 'USD')).toBe('−$12,345,678,901,234,567,890.12');
	});

	it.each([
		['USD', '$0.00'],
		[null, '0.00']
	])('has no sign when a debt rounds to zero in %s', (code, expected) => {
		expect(formatMoney('-0.004', code)).toBe(expected);
	});
});

describe('formatQuantity', () => {
	it.each([
		['-1850.750000000000000001', '−1,850.750000000000000001'],
		['42.125', '42.125'],
		['0', '0'],
		['1000000', '1,000,000'],
		['0.000000000000000001', '0.000000000000000001'],
		['12345678901234567890.123456789012345678', '12,345,678,901,234,567,890.123456789012345678']
	])('writes %s as %s', (amount, expected) => {
		expect(formatQuantity(amount)).toBe(expected);
	});
});
