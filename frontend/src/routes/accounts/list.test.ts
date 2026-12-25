import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	countAmount,
	expectAmount,
	findAlert,
	lineAround,
	linksAbove,
	open,
	outline,
	press,
	rowOf,
	textOf,
	textOutsideTables
} from './testing/harness';

const NOV_15 = '2026-11-15T12:00:00Z';
const DEC_15 = '2026-12-15T12:00:00Z';

async function openList(): Promise<HTMLElement> {
	await open('/accounts');
	return screen.findByRole('table', { name: 'Accounts' });
}

describe('the accounts list', () => {
	it('groups accounts by bank with subtotals, in order, and links to each', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		const home = backend.addAsset('12 Elm St');
		backend.addRate(etf, '295', '2026-12-20T15:00:00Z');
		backend.addRate(home, '650000', DEC_15);
		const visa = backend.addAccount(
			{ name: 'Visa', institution_name: 'Chase', mask: '9014' },
			// New Year's Eve in New York, already January in UTC.
			[[dollar, ['2026-01-01T03:00:00Z', '-450']]]
		);
		backend.addAccount({ name: 'Wallet' });
		backend.addAccount({ name: 'Roth', institution_name: 'Vanguard' }, [[dollar, [DEC_15, '100']]]);
		backend.addAccount({ name: 'Everyday', institution_name: 'Mercury', mask: '4821' }, [
			[dollar, ['2026-12-16T02:00:00Z', '5420.5']]
		]);
		backend.addAccount({ name: 'House' }, [[home, [DEC_15, '1']]]);
		backend.addAccount({ name: 'Brokerage', institution_name: 'Vanguard' }, [
			[dollar, [DEC_15, '1850.75']],
			[etf, [DEC_15, '42.1']]
		]);

		const table = await openList();

		expect(screen.getByRole('heading', { level: 1, name: 'Accounts' })).toBeVisible();
		expect(linksAbove(), 'a main section has nothing above it').toEqual([]);
		expect(screen.getByText('Net worth')).toBeVisible();
		expectAmount(textOutsideTables(), '$669,340.75');

		expect(
			outline(table, [
				'Chase',
				'Visa',
				'Mercury',
				'Everyday',
				'Vanguard',
				'Brokerage',
				'Roth',
				'No bank',
				'House',
				'Wallet'
			])
		).toEqual([
			'Chase',
			'Visa',
			'Mercury',
			'Everyday',
			'Vanguard',
			'Brokerage',
			'Roth',
			'No bank',
			'House',
			'Wallet'
		]);

		for (const [name, ...contents] of [
			['Chase', '−$450.00'],
			['Visa', '−$450.00'],
			['Mercury', '$5,420.50'],
			['Everyday', '$5,420.50'],
			['Vanguard', '$14,370.25'],
			['Brokerage', '$14,270.25'],
			['Roth', '$100.00'],
			['No bank', '$650,000.00'],
			['House', '$650,000.00']
		] as [string, ...string[]][]) {
			for (const content of contents) expectAmount(textOf(rowOf(table, name)), content);
		}

		expect(rowOf(table, 'Wallet')).toHaveTextContent('Empty');
		expect(rowOf(table, 'Visa')).toHaveTextContent('9014');
		expect(rowOf(table, 'Visa')).toHaveTextContent('Dec 31, 2025');
		expect(rowOf(table, 'Everyday')).toHaveTextContent('4821');
		expect(rowOf(table, 'Everyday')).toHaveTextContent('Dec 15');
		expect(rowOf(table, 'Everyday')).not.toHaveTextContent('2026');
		// The price is newer than the quantities.
		expect(rowOf(table, 'Brokerage')).toHaveTextContent('Dec 20');
		expect(rowOf(table, 'Wallet')).toHaveTextContent('Never');

		expect(within(table).getByRole('link', { name: 'Visa' })).toHaveAttribute(
			'href',
			`/accounts/${visa.id}`
		);
		expect(screen.getByRole('link', { name: 'Add account' })).toHaveAttribute(
			'href',
			'/accounts/new'
		);
		expect(screen.queryByRole('link', { name: 'Add a price' })).toBeNull();
		expect(screen.queryByRole('button', { name: /archived/i })).toBeNull();
	});

	it('never counts something without a price as zero', async () => {
		const dollar = backend.addDollar();
		const painting = backend.addAsset('Painting');
		const coin = backend.addAsset('Coin');
		const bike = backend.addAsset('Sold bike');
		const unknown = backend.addAsset('Unknown Currency', null, true);
		// Holds none any more, so this is not where a price is needed.
		backend.addAccount({ name: 'Annex', institution_name: 'Ally' }, [
			[painting, [NOV_15, '1'], [DEC_15, '0']]
		]);
		const attic = backend.addAccount({ name: 'Attic', institution_name: 'Ally' }, [
			[painting, [DEC_15, '1']]
		]);
		backend.addAccount({ name: 'Mixed', institution_name: 'Vanguard' }, [
			[dollar, [DEC_15, '100']],
			[painting, [DEC_15, '2']]
		]);
		const safe = backend.addAccount({ name: 'Safe', institution_name: 'Vanguard' }, [
			[coin, [DEC_15, '3']]
		]);
		backend.addAccount({ name: 'Travel card' }, [
			[dollar, [DEC_15, '50']],
			[unknown, [DEC_15, '7']],
			[bike, [DEC_15, '0']]
		]);

		const table = await openList();

		expectAmount(textOutsideTables(), '$150.00');
		expectAmount(textOf(rowOf(table, 'Annex')), '$0.00');
		for (const name of ['Attic', 'Safe']) {
			expect(rowOf(table, name)).toHaveTextContent('No price');
			expect(rowOf(table, name)).not.toHaveTextContent('$0.00');
		}
		expectAmount(textOf(rowOf(table, 'Mixed')), '$100.00');
		expect(rowOf(table, 'Mixed')).toHaveTextContent('Painting');
		expectAmount(textOf(rowOf(table, 'Travel card')), '$50.00');
		expect(rowOf(table, 'Travel card')).toHaveTextContent('Unknown Currency');

		const links = screen.getAllByRole('link', { name: 'Add a price' });
		const linkTo = (account: typeof attic) =>
			links.find(
				(link) =>
					link.getAttribute('href') === `/accounts/${account.id}?holding=${account.holdings[0]!.id}`
			)!;
		expect(links).toHaveLength(2);
		expect(lineAround(linkTo(attic), 'Painting')).toMatch(/Attic.*Mixed/);
		expect(lineAround(linkTo(attic), 'Painting')).not.toMatch(/Coin|Annex/);
		expect(lineAround(linkTo(safe), 'Coin')).toContain('Safe');

		expect(textOutsideTables()).toMatch(/Unknown Currency.*Travel card|Travel card.*Unknown/);
		expect(document.body).not.toHaveTextContent('Sold bike');
	});

	it('says "No price" for net worth and a bank when nothing in them can be valued', async () => {
		backend.addDollar();
		const painting = backend.addAsset('Painting');
		const unknown = backend.addAsset('Unknown Currency', null, true);
		backend.addAccount({ name: 'Attic', institution_name: 'Ally' }, [[painting, [DEC_15, '1']]]);
		backend.addAccount({ name: 'Travel card' }, [[unknown, [DEC_15, '7']]]);

		const table = await openList();

		expect(textOutsideTables()).toContain('No price');
		for (const bank of ['Ally', 'No bank']) {
			expect(rowOf(table, bank)).toHaveTextContent('No price');
		}
		expect(document.body).not.toHaveTextContent('$0.00');
	});

	it("names what a bank's subtotal leaves out", async () => {
		const dollar = backend.addDollar();
		const painting = backend.addAsset('Painting');
		backend.addAccount({ name: 'Cash', institution_name: 'Ally' }, [[dollar, [DEC_15, '100']]]);
		backend.addAccount({ name: 'Vault', institution_name: 'Ally' }, [[painting, [DEC_15, '1']]]);
		backend.addAccount({ name: 'Visa', institution_name: 'Chase' }, [[dollar, [DEC_15, '-30']]]);

		const table = await openList();

		expectAmount(textOf(rowOf(table, 'Ally')), '$100.00');
		expect(rowOf(table, 'Ally')).toHaveTextContent(/Leaves out.*Painting/);
		expectAmount(textOf(rowOf(table, 'Chase')), '−$30.00');
		expect(rowOf(table, 'Chase')).not.toHaveTextContent('Leaves out');
		expectAmount(textOutsideTables(), '$70.00');
	});

	it('keeps archived accounts apart and out of every total', async () => {
		const dollar = backend.addDollar();
		backend.addAccount({ name: 'Everyday', institution_name: 'Mercury' }, [
			[dollar, [DEC_15, '100']]
		]);
		backend.addAccount({ name: 'Old savings', institution_name: 'Mercury', status: 'archived' }, [
			[dollar, [DEC_15, '7000']]
		]);
		backend.addAccount({ name: 'Old card', institution_name: 'Ally', status: 'archived' }, [
			[dollar, [DEC_15, '-30']]
		]);

		const table = await openList();
		expect(screen.queryByRole('table', { name: 'Archived' })).toBeNull();
		expect(document.body).not.toHaveTextContent('Old savings');

		await press('Show 2 archived accounts');

		const archived = await screen.findByRole('table', { name: 'Archived' });
		expectAmount(textOf(rowOf(archived, 'Old savings')), '$7,000.00');
		expectAmount(textOf(rowOf(archived, 'Old card')), '−$30.00');
		expect(outline(table, ['Mercury', 'Everyday', 'Ally', 'Old'])).toEqual(['Mercury', 'Everyday']);
		expectAmount(textOf(rowOf(table, 'Mercury')), '$100.00');
		expectAmount(textOutsideTables(), '$100.00');

		await press('Hide archived accounts');
		await waitFor(() => expect(screen.queryByRole('table', { name: 'Archived' })).toBeNull());
	});

	it('calls an account with nothing in it empty, which is not the same as zero', async () => {
		const dollar = backend.addDollar();
		backend.addAccount({ name: 'Everyday' }, [[dollar, [DEC_15, '100']]]);
		backend.addAccount({ name: 'Fresh', institution_name: 'Ally' });
		backend.addAccount({ name: 'Visa', institution_name: 'Chase' }, [[dollar, [DEC_15, '0']]]);
		backend.addAccount({ name: 'Old savings', status: 'archived' });

		const table = await openList();

		const empty = rowOf(table, 'Fresh');
		expect(empty).toHaveTextContent('Empty');
		expect(countAmount(textOf(empty), '$0.00')).toBe(0);
		expectAmount(textOf(rowOf(table, 'Visa')), '$0.00');
		expect(rowOf(table, 'Visa')).not.toHaveTextContent('Empty');
		// Totals are totals, whatever they are made of.
		for (const bank of ['Ally', 'Chase']) expectAmount(textOf(rowOf(table, bank)), '$0.00');
		expectAmount(textOutsideTables(), '$100.00');

		await press('Show 1 archived account');
		const archived = await screen.findByRole('table', { name: 'Archived' });
		expect(rowOf(archived, 'Old savings')).toHaveTextContent('Empty');
	});

	it('counts a single archived account in the singular', async () => {
		const dollar = backend.addDollar();
		backend.addAccount({ name: 'Everyday' }, [[dollar, [DEC_15, '100']]]);
		backend.addAccount({ name: 'Old savings', status: 'archived' });

		await openList();

		expect(await screen.findByRole('button', { name: 'Show 1 archived account' })).toBeVisible();
	});

	it('offers to add the first account', async () => {
		backend.addDollar();

		await open('/accounts');

		expect(await screen.findByText('No accounts yet', { exact: false })).toBeVisible();
		for (const link of screen.getAllByRole('link', { name: 'Add account' })) {
			expect(link).toHaveAttribute('href', '/accounts/new');
		}
	});

	it('says when the app is unreachable and loads on "Try again"', async () => {
		const dollar = backend.addDollar();
		backend.addAccount({ name: 'Everyday' }, [[dollar, [DEC_15, '100']]]);
		backend.offline = true;

		await open('/accounts');
		await findAlert("Couldn't reach the app. Check that it's running, then try again.");
		expect(screen.queryByRole('heading', { name: 'Choose your main currency' })).toBeNull();
		expect(document.body).not.toHaveTextContent('No accounts yet');

		backend.offline = false;
		await press('Try again');
		const table = await screen.findByRole('table', { name: 'Accounts' });
		expectAmount(textOf(rowOf(table, 'Everyday')), '$100.00');
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it("shows the backend's reason when only the values fail to load", async () => {
		const dollar = backend.addDollar();
		backend.addAccount({ name: 'Everyday' }, [[dollar, [DEC_15, '100']]]);
		backend.failNext('GET', /valuation$/, 'The database is locked');

		await open('/accounts');
		await findAlert('The database is locked');
		expect(document.body).not.toHaveTextContent('$0.00');

		await press('Try again');
		const table = await screen.findByRole('table', { name: 'Accounts' });
		expectAmount(textOf(rowOf(table, 'Everyday')), '$100.00');
	});
});
