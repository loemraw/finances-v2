import { screen, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	countAmount,
	expectAmount,
	open,
	pathTo,
	press,
	rowOf,
	textOf
} from './testing/harness';

/**
 * Wherever a quantity is, a currency has at least its usual decimals, as the browser knows them.
 * Anything else is as recorded. The table "History" has its own tests.
 */

const NOV_15 = '2026-11-15';
const DEC_15 = '2026-12-15';

function addHoldings() {
	backend.addDollar();
	const euro = backend.addAsset('EUR', 'Euro');
	const yen = backend.addAsset('JPY', 'Yen');
	const etf = backend.addAsset('VTI', 'Total Market ETF');
	const brokerage = backend.addAccount({ name: 'Brokerage' }, [
		[euro, [NOV_15, '3779'], [DEC_15, '3780']],
		[yen, [DEC_15, '500']],
		[etf, [DEC_15, '310']]
	]);
	backend.addAccount({ name: 'Roth' }, [
		[euro, [DEC_15, '13.8']],
		[etf, [DEC_15, '0.5']]
	]);
	backend.addAccount({ name: 'Purse' }, [[euro, [DEC_15, '1.005']]]);
	return { brokerage };
}

describe('quantities have the usual decimals of a currency', () => {
	it('by asset, in the total and in each share', async () => {
		addHoldings();
		await open('/accounts?by=asset');

		const table = await screen.findByRole('table', { name: 'Assets' });
		const wordsOf = (name: RegExp) =>
			within(table)
				.getAllByRole('row')
				.map(textOf)
				.filter((words) => name.test(words))
				.join(' / ');
		expectAmount(wordsOf(/EUR|Euro/), '3,794.805');
		expectAmount(wordsOf(/JPY|Yen/), '500');
		expectAmount(wordsOf(/VTI|Total Market ETF/), '310.5');
		for (const amount of ['3,780.00', '500', '310']) expectAmount(wordsOf(/Brokerage/), amount);
		for (const amount of ['13.80', '0.5']) expectAmount(wordsOf(/Roth/), amount);
		expectAmount(wordsOf(/Purse/), '1.005');
	});

	it("on an account's page", async () => {
		const { brokerage } = addHoldings();
		await open(pathTo(brokerage));

		const table = await screen.findByRole('table', { name: 'Holdings' });
		expectAmount(textOf(rowOf(table, 'EUR')), '3,780.00');
		expectAmount(textOf(rowOf(table, 'JPY')), '500');
		expectAmount(textOf(rowOf(table, 'VTI')), '310');
	});

	it('in the list without a main asset', async () => {
		addHoldings();
		backend.main = null;
		await open('/accounts');

		const table = await screen.findByRole('table', { name: 'Accounts' });
		const brokerage = textOf(rowOf(table, 'Brokerage'));
		for (const amount of ['3,780.00', '500', '310']) expectAmount(brokerage, amount);
		for (const amount of ['13.80', '0.5']) expectAmount(textOf(rowOf(table, 'Roth')), amount);
		expectAmount(textOf(rowOf(table, 'Purse')), '1.005');
	});

	it('in the question before deleting an entry', async () => {
		const { brokerage } = addHoldings();
		await open(pathTo(brokerage, '?holding=EUR'));
		const ask = 'Delete entry for Dec 15, 2026';
		await screen.findByRole('button', { name: ask });
		const mentions = () => countAmount(textOf(document.body), '3,779.00');
		const before = mentions();

		await press(ask);
		await screen.findByRole('button', { name: 'Keep entry' });

		expect(mentions(), 'what it goes back to').toBeGreaterThan(before);
		expect(textOf(document.body)).not.toMatch(/3,7(79|80)(?![\d.])/);
	});
});
