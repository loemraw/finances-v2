import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	address,
	backend,
	expectAmount,
	expectLeadsTo,
	open,
	pathTo,
	pick,
	textOf,
	textOutsideTables
} from './testing/harness';

const DEC_15 = '2026-12-15';

const byAccount = () => screen.queryByRole('table', { name: 'Accounts' });
const byAsset = () => screen.queryByRole('table', { name: 'Assets' });

interface Group {
	asset: string;
	row: HTMLElement;
	accounts: { name: string; row: HTMLElement }[];
}

/** The rows of the table: each asset, by a word that names it, with its accounts under it. */
function groups(assets: Record<string, RegExp>, accounts: string[]): Group[] {
	const found: Group[] = [];
	for (const row of within(byAsset()!).getAllByRole('row')) {
		const words = textOf(row);
		const name = accounts.find((account) => words.includes(account));
		const asset = Object.keys(assets).find((key) => assets[key]!.test(words));
		if (name !== undefined) found.at(-1)!.accounts.push({ name, row });
		else if (asset !== undefined) found.push({ asset, row, accounts: [] });
	}
	return found;
}

function addHoldings() {
	const dollar = backend.addDollar();
	const etf = backend.addAsset('VTI', 'Total Market ETF');
	const coin = backend.addAsset('BTC', 'Bitcoin');
	const painting = backend.addAsset('Painting');
	const bike = backend.addAsset('Sold bike');
	backend.addPrice(etf, '295', DEC_15);
	backend.addPrice(coin, '0.5', DEC_15);
	const brokerage = backend.addAccount({ name: 'Brokerage', bank: 'Vanguard' }, [
		[dollar, [DEC_15, '1850.75']],
		[etf, [DEC_15, '42.1']],
		[bike, ['2026-11-15', '1'], [DEC_15, '0']]
	]);
	backend.addAccount({ name: 'Roth', bank: 'Fidelity' }, [[etf, [DEC_15, '7.9']]]);
	backend.addAccount({ name: 'Visa', bank: 'Chase', kind: 'credit_card' }, [
		[dollar, [DEC_15, '-450']]
	]);
	backend.addAccount({ name: 'Attic', kind: 'other' }, [
		[painting, [DEC_15, '2']],
		[coin, [DEC_15, '3']]
	]);
	backend.addAccount({ name: 'Old broker', closed: '2026-03-01' }, [[etf, [DEC_15, '1000']]]);
	return { brokerage };
}

const ASSETS = {
	USD: /USD|US Dollar/,
	VTI: /VTI|Total Market ETF/,
	BTC: /BTC|Bitcoin/,
	Painting: /Painting/
};
const ACCOUNTS = ['Brokerage', 'Roth', 'Visa', 'Attic', 'Old broker'];

describe('the accounts by asset', () => {
	it('lists each asset with its total, and the share of each account under it', async () => {
		const { brokerage } = addHoldings();
		await open('/accounts?by=asset');

		await screen.findByRole('table', { name: 'Assets' });
		const [etf, dollar, coin, painting, ...others] = groups(ASSETS, ACCOUNTS);

		// By value, highest first, and what has no price last.
		expect([etf, dollar, coin, painting].map((group) => group?.asset)).toEqual([
			'VTI',
			'USD',
			'BTC',
			'Painting'
		]);
		expect(others).toEqual([]);

		for (const amount of ['50', '$295.00', '$14,750.00']) expectAmount(textOf(etf!.row), amount);
		expect(etf!.accounts.map(({ name }) => name).sort()).toEqual(['Brokerage', 'Roth']);
		const shareOf = (group: Group, name: string) =>
			textOf(group.accounts.find((account) => account.name === name)!.row);
		for (const amount of ['42.1', '$12,419.50']) expectAmount(shareOf(etf!, 'Brokerage'), amount);
		for (const amount of ['7.9', '$2,330.50']) expectAmount(shareOf(etf!, 'Roth'), amount);

		expectAmount(textOf(dollar!.row), '$1,400.75');
		expect(textOf(dollar!.row)).not.toMatch(/\$1\.00|No price/);
		expectAmount(shareOf(dollar!, 'Visa'), '−$450.00');

		expectAmount(textOf(painting!.row), '2');
		expect(painting!.row).toHaveTextContent('No price');
		expect(painting!.row).not.toHaveTextContent('$0.00');
		expect(document.body).not.toHaveTextContent('Sold bike');

		const link = within(etf!.accounts[0]!.row.closest('table')!).getAllByRole('link', {
			name: 'Brokerage'
		})[0]!;
		expectLeadsTo(link, pathTo(brokerage));
	});

	it('is a choice beside "By account", with the same net worth, kept in the address', async () => {
		addHoldings();
		await open('/accounts');
		await waitFor(() => expect(byAccount()).toBeVisible());
		expect(byAsset()).toBeNull();
		expect(textOutsideTables()).toContain('Net worth');
		expectAmount(textOutsideTables(), '$16,152.25');

		await pick('By asset');

		expect(address()).toBe('/accounts?by=asset');
		await waitFor(() => expect(byAsset()).toBeVisible());
		expect(byAccount()).toBeNull();
		expect(textOutsideTables()).toContain('Net worth');
		expectAmount(textOutsideTables(), '$16,152.25');

		await pick('By account');

		await waitFor(() => expect(byAccount()).toBeVisible());
		expect(byAsset()).toBeNull();
		expect(address()).not.toContain('asset');
	});

	it('follows the address, as when going back', async () => {
		addHoldings();
		await open('/accounts?by=asset');
		expect(byAsset()).toBeVisible();

		await open('/accounts');
		expect(byAccount()).toBeVisible();
		expect(byAsset()).toBeNull();

		await open('/accounts?by=asset');
		expect(byAsset()).toBeVisible();
		expect(byAccount()).toBeNull();
	});

	it('says that there are no accounts yet', async () => {
		backend.addDollar();
		await open('/accounts?by=asset');

		expect(await screen.findByText('No accounts yet', { exact: false })).toBeVisible();
	});
});
