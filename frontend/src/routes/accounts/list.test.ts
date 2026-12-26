import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	countAmount,
	expectAmount,
	expectLeadsTo,
	field,
	findAlert,
	hrefOf,
	lineAround,
	linksAbove,
	open,
	outline,
	pathTo,
	press,
	rowOf,
	textOf,
	textOutsideTables
} from './testing/harness';

const NOV_15 = '2026-11-15';
const DEC_15 = '2026-12-15';
const CLOSED = '2026-03-01';

async function openList(): Promise<HTMLElement> {
	await open('/accounts');
	return screen.findByRole('table', { name: 'Accounts' });
}

describe('the accounts list', () => {
	it('groups accounts by bank with subtotals, in order, and links to each', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		const home = backend.addAsset('12 Elm St');
		backend.addPrice(etf, '295', '2026-12-20');
		backend.addPrice(home, '650000', DEC_15);
		const visa = backend.addAccount(
			{ name: 'Visa', bank: 'Chase', last4: '9014', kind: 'credit_card' },
			[[dollar, ['2025-12-31', '-450']]]
		);
		backend.addAccount({ name: 'Wallet' });
		backend.addAccount({ name: 'Roth', bank: 'Vanguard' }, [[dollar, [DEC_15, '100']]]);
		const everyday = backend.addAccount({ name: 'Everyday', bank: 'Mercury Bank', last4: '4821' }, [
			[dollar, [DEC_15, '5420.5']]
		]);
		backend.addAccount({ name: 'House', kind: 'other' }, [[home, [DEC_15, '1']]]);
		backend.addAccount({ name: 'Brokerage', bank: 'Vanguard', kind: 'investments' }, [
			[dollar, [DEC_15, '1850.75']],
			[etf, [DEC_15, '42.1']]
		]);

		const table = await openList();

		expect(screen.getByRole('heading', { level: 1, name: 'Accounts' })).toBeVisible();
		expect(linksAbove(), 'a main section has nothing above it').toEqual([]);
		expect(screen.getByText('Net worth')).toBeVisible();
		expectAmount(textOutsideTables(), '$669,340.75');

		const inOrder = [
			...['Chase', 'Visa'],
			...['Mercury Bank', 'Everyday'],
			...['Vanguard', 'Brokerage', 'Roth'],
			...['No bank', 'House', 'Wallet']
		];
		expect(outline(table, inOrder)).toEqual(inOrder);

		for (const [name, content] of [
			['Chase', '−$450.00'],
			['Visa', '−$450.00'],
			['Mercury Bank', '$5,420.50'],
			['Everyday', '$5,420.50'],
			['Vanguard', '$14,370.25'],
			['Brokerage', '$14,270.25'],
			['Roth', '$100.00'],
			['No bank', '$650,000.00'],
			['House', '$650,000.00']
		] as const) {
			expectAmount(textOf(rowOf(table, name)), content);
		}

		expect(rowOf(table, 'Wallet')).toHaveTextContent('Empty');
		expect(rowOf(table, 'Visa')).toHaveTextContent('9014');
		expect(rowOf(table, 'Visa')).toHaveTextContent('Dec 31, 2025');
		expect(rowOf(table, 'Everyday')).toHaveTextContent('4821');
		// A date is a day, not midnight in UTC, which is still the day before in New York.
		expect(rowOf(table, 'Everyday')).toHaveTextContent('Dec 15');
		expect(rowOf(table, 'Everyday')).not.toHaveTextContent('2026');
		// The price is newer than the quantities.
		expect(rowOf(table, 'Brokerage')).toHaveTextContent('Dec 20');
		expect(rowOf(table, 'Wallet')).toHaveTextContent('Never');

		for (const account of [visa, everyday]) {
			expectLeadsTo(within(table).getByRole('link', { name: account.name }), pathTo(account));
		}
		expectLeadsTo(screen.getByRole('link', { name: 'Add account' }), '/accounts/new');
		expect(screen.queryByRole('link', { name: 'Add a price' })).toBeNull();
		expect(screen.queryByRole('button', { name: /archived/i })).toBeNull();
	});

	it('never counts something without a price as zero', async () => {
		const dollar = backend.addDollar();
		const painting = backend.addAsset('Painting');
		const coin = backend.addAsset('Coin');
		const bike = backend.addAsset('Sold bike');
		// Holds none any more, so this is not where a price is needed.
		backend.addAccount({ name: 'Annex', bank: 'Ally' }, [[painting, [NOV_15, '1'], [DEC_15, '0']]]);
		const attic = backend.addAccount({ name: 'Attic', bank: 'Ally' }, [[painting, [DEC_15, '1']]]);
		backend.addAccount({ name: 'Mixed', bank: 'Vanguard' }, [
			[dollar, [DEC_15, '100']],
			[painting, [DEC_15, '2']]
		]);
		const safe = backend.addAccount({ name: 'Safe', bank: 'Vanguard' }, [[coin, [DEC_15, '3']]]);
		backend.addAccount({ name: 'Garage' }, [
			[dollar, [DEC_15, '50']],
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
		expect(rowOf(table, 'Mixed')).toHaveTextContent(/Leaves out.*Painting/);
		expectAmount(textOf(rowOf(table, 'Garage')), '$50.00');
		expect(rowOf(table, 'Garage')).not.toHaveTextContent('Leaves out');

		const links = screen.getAllByRole('link', { name: 'Add a price' });
		expect(links).toHaveLength(2);
		const linkTo = (account: typeof attic) =>
			links.find((link) => hrefOf(link)?.startsWith(`${pathTo(account)}?`))!;
		expect(lineAround(linkTo(attic), 'Painting')).toMatch(/Attic.*Mixed/);
		expect(lineAround(linkTo(attic), 'Painting')).not.toMatch(/Coin|Annex/);
		expect(lineAround(linkTo(safe), 'Coin')).toContain('Safe');
		expect(document.body).not.toHaveTextContent('Sold bike');
	});

	it('leads from "Add a price" to the form for what has none', async () => {
		const dollar = backend.addDollar();
		const painting = backend.addAsset('Painting & frame');
		backend.addAccount({ name: 'Attic' }, [
			[dollar, [DEC_15, '10']],
			[painting, [DEC_15, '1']]
		]);
		await openList();

		await open(hrefOf(screen.getByRole('link', { name: 'Add a price' }))!);

		const form = await screen.findByRole('form', { name: 'Update Painting & frame' });
		await waitFor(() => expect(field('Price of one (USD)', form)).toHaveFocus());
	});

	it('leads to accounts whatever is in their name', async () => {
		backend.addDollar();
		const names = ['Cash/Wallet', 'Café 50% & more?', 'Safe #2'];
		const accounts = names.map((name) => backend.addAccount({ name, bank: 'Ally Bank' }));
		const table = await openList();
		const links = names.map((name) => hrefOf(within(table).getByRole('link', { name }))!);
		expect(links).toEqual(accounts.map((account) => pathTo(account)));

		for (const [index, name] of names.entries()) {
			await open(links[index]!);
			expect(await screen.findByRole('heading', { level: 1, name })).toBeVisible();
			const edit = screen.getByRole('link', { name: 'Edit account' });
			expectLeadsTo(edit, `${links[index]}/edit`);

			await open(hrefOf(edit)!);
			await screen.findByRole('heading', { level: 1, name: 'Edit account' });
			expect(field('Name')).toHaveValue(name);
			expectLeadsTo(screen.getByRole('link', { name: 'Cancel' }), links[index]!);
		}
	});

	it('says "No price" for net worth and a bank when nothing in them can be valued', async () => {
		backend.addDollar();
		const painting = backend.addAsset('Painting');
		backend.addAccount({ name: 'Attic', bank: 'Ally' }, [[painting, [DEC_15, '1']]]);
		backend.addAccount({ name: 'Cellar' }, [[painting, [DEC_15, '7']]]);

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
		backend.addAccount({ name: 'Cash', bank: 'Ally' }, [[dollar, [DEC_15, '100']]]);
		backend.addAccount({ name: 'Vault', bank: 'Ally' }, [[painting, [DEC_15, '1']]]);
		backend.addAccount({ name: 'Visa', bank: 'Chase' }, [[dollar, [DEC_15, '-30']]]);

		const table = await openList();

		expectAmount(textOf(rowOf(table, 'Ally')), '$100.00');
		expect(rowOf(table, 'Ally')).toHaveTextContent(/Leaves out.*Painting/);
		expectAmount(textOf(rowOf(table, 'Chase')), '−$30.00');
		expect(rowOf(table, 'Chase')).not.toHaveTextContent('Leaves out');
		expectAmount(textOutsideTables(), '$70.00');
	});

	it('keeps archived accounts apart and out of every total', async () => {
		const dollar = backend.addDollar();
		backend.addAccount({ name: 'Everyday', bank: 'Mercury' }, [[dollar, [DEC_15, '100']]]);
		backend.addAccount({ name: 'Old savings', bank: 'Mercury', closed: CLOSED }, [
			[dollar, [DEC_15, '7000']]
		]);
		backend.addAccount({ name: 'Old card', bank: 'Ally', kind: 'credit_card', closed: CLOSED }, [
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
		backend.addAccount({ name: 'Fresh', bank: 'Ally' });
		backend.addAccount({ name: 'Visa', bank: 'Chase' }, [[dollar, [DEC_15, '0']]]);
		backend.addAccount({ name: 'Old savings', closed: CLOSED });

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

	it('offers to add the first account', async () => {
		backend.addDollar();

		await open('/accounts');

		expect(await screen.findByText('No accounts yet', { exact: false })).toBeVisible();
		for (const link of screen.getAllByRole('link', { name: 'Add account' })) {
			expectLeadsTo(link, '/accounts/new');
		}
	});

	it('says when the app is unreachable and loads on "Try again"', async () => {
		const dollar = backend.addDollar();
		backend.addAccount({ name: 'Everyday' }, [[dollar, [DEC_15, '100']]]);
		backend.offline = true;

		await open('/accounts');
		await findAlert("Couldn't reach the app. Check that it's running, then try again.");
		for (const words of ['No accounts yet', 'Choose your main asset']) {
			expect(document.body).not.toHaveTextContent(words);
		}

		backend.offline = false;
		await press('Try again');
		const table = await screen.findByRole('table', { name: 'Accounts' });
		expectAmount(textOf(rowOf(table, 'Everyday')), '$100.00');
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it("shows the backend's reason when the accounts fail to load", async () => {
		const dollar = backend.addDollar();
		backend.addAccount({ name: 'Everyday' }, [[dollar, [DEC_15, '100']]]);
		backend.failNext('GET', /accounts$/, 'The database is locked');

		await open('/accounts');
		await findAlert('The database is locked');
		expect(document.body).not.toHaveTextContent('$0.00');

		await press('Try again');
		const table = await screen.findByRole('table', { name: 'Accounts' });
		expectAmount(textOf(rowOf(table, 'Everyday')), '$100.00');
	});
});
