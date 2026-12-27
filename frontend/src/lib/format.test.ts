import { afterEach, describe, expect, it, vi } from 'vitest';
import { formatMoney, formatPrice, formatQuantity, formatWhen } from './format';

describe('formatWhen', () => {
	afterEach(() => vi.useRealTimers());

	it.each([
		[new Date(2027, 0, 1, 0, 5), 'tomorrow, 12:05 AM'],
		[new Date(2026, 11, 31, 6, 31), 'today, 6:31 AM'],
		[new Date(2026, 11, 30, 23, 59), 'yesterday, 11:59 PM'],
		[new Date(2026, 11, 29, 15, 5), 'Dec 29, 3:05 PM'],
		[new Date(2025, 11, 31, 15, 5), 'Dec 31, 2025, 3:05 PM']
	])('writes %s as %s', (moment, expected) => {
		vi.useFakeTimers({ now: new Date(2026, 11, 31, 22, 0), toFake: ['Date'] });
		expect(formatWhen(moment.toISOString()).replaceAll('\u202f', ' ')).toBe(expected);
	});
});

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

describe('formatPrice', () => {
	it.each([
		['0.5', 'USD', '$0.50'],
		['0.1234567', 'USD', '$0.1235'],
		['0.00001234', 'USD', '$0.00001234'],
		['0.000012345678', 'USD', '$0.00001235'],
		['0.00001', 'USD', '$0.00001'],
		['0.000000000000000001', 'USD', '$0.000000000000000001'],
		// Four digits are 0.1000, which says no more than 0.10.
		['0.10004', 'USD', '$0.10'],
		['0.99999', 'USD', '$1.00'],
		['0.5', 'JPY', '¥0.5'],
		['0.001234', 'XAU2', '0.001234 XAU2'],
		['0.001234', null, '0.001234']
	])('writes %s in %s as %s', (amount, code, expected) => {
		expect(formatPrice(amount, code)).toBe(expected);
	});

	it.each([
		['0', '$0.00'],
		['1', '$1.00'],
		['1.23456', '$1.23'],
		['1234.567', '$1,234.57']
	])('writes %s like any other money', (amount, expected) => {
		expect(formatPrice(amount, 'USD')).toBe(expected);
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
