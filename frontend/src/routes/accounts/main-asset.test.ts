import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	choose,
	expectAmount,
	field,
	fillInMain,
	findAlert,
	findField,
	noField,
	open,
	openMainForm,
	optionsOf,
	pathTo,
	press,
	rowOf,
	settle,
	submitOf,
	textOf,
	textOutsideTables,
	type
} from './testing/harness';

const DEC_15 = '2026-12-15';

const accountsTable = () => screen.findByRole('table', { name: 'Accounts' });
const holdingsTable = () => screen.findByRole('table', { name: 'Holdings' });

/** That nothing says what anything is worth, or that a price for it is missing. */
function expectNoValues(): void {
	expect(textOf(document.body)).not.toMatch(/\$|no price|leaves out/i);
	// The page may explain what a main asset is for, but quantities are only in the tables.
	expect(screen.queryByText('Net worth')).toBeNull();
	expect(textOutsideTables()).not.toMatch(/net worth\W*\d|\d[.,]\d/i);
	expect(screen.queryByRole('link', { name: 'Add a price' })).toBeNull();
}

/** Books without a main asset, with dollars and VTI in Brokerage and a debt on Visa. */
function addHoldings() {
	const dollar = backend.addAsset('USD', 'US Dollar');
	const etf = backend.addAsset('VTI', 'Total Market ETF');
	const brokerage = backend.addAccount({ name: 'Brokerage', bank: 'Vanguard' }, [
		[dollar, [DEC_15, '1850.75']],
		[etf, [DEC_15, '42.1']]
	]);
	backend.addAccount({ name: 'Visa', bank: 'Chase', kind: 'credit_card' }, [
		[dollar, [DEC_15, '-450']]
	]);
	return { dollar, etf, brokerage };
}

describe('without a main asset', () => {
	it('lists the accounts with their quantities', async () => {
		addHoldings();
		await open('/accounts');

		const table = await accountsTable();
		expect(screen.getByRole('heading', { level: 1, name: 'Accounts' })).toBeVisible();
		for (const amount of ['1,850.75', '42.1']) {
			expectAmount(textOf(rowOf(table, 'Brokerage')), amount);
		}
		expectAmount(textOf(rowOf(table, 'Visa')), '−450.00');
		expectNoValues();
	});

	it('lists the assets with their quantities', async () => {
		addHoldings();
		await open('/accounts?by=asset');

		await screen.findByRole('table', { name: 'Assets' });
		expectAmount(textOf(document.body), '1,400.75');
		expectAmount(textOf(document.body), '42.1');
		expectNoValues();
	});

	it('can still add the first account', async () => {
		await open('/accounts');
		expect(await screen.findByText('No accounts yet', { exact: false })).toBeVisible();

		await open('/accounts/new');
		expect(await screen.findByRole('heading', { level: 1, name: 'Add account' })).toBeVisible();
		expect(field('Name')).toHaveValue('');
	});

	it('shows what an account holds, and updates its quantity', async () => {
		const { brokerage, etf } = addHoldings();
		await open(pathTo(brokerage));

		const table = await holdingsTable();
		expectAmount(textOf(rowOf(table, 'VTI')), '42.1');
		expectAmount(textOf(rowOf(table, 'USD')), '1,850.75');
		expectNoValues();

		await press('Update VTI');
		const form = await screen.findByRole('form', { name: 'Update VTI' });
		expect(noField(/^Price/, form), 'there is nothing to say a price in').toBe(true);
		await type(field('Quantity', form), '45');
		await press('Save', form);

		await waitFor(() => expect(backend.quantityOf(brokerage, etf)).toBe('45'));
		await waitFor(async () => {
			expectAmount(textOf(rowOf(await holdingsTable(), 'VTI')), '45');
		});
	});

	it('adds the first thing there is to an account', async () => {
		const account = backend.addAccount({ name: 'Everyday' });
		await open(pathTo(account));

		const form = await screen.findByRole('form', { name: 'Add holding' });
		await choose(field("What's in it?", form), 'Something new…');
		await type(await findField('What is it?', form), 'US Dollar');
		await type(field('Ticker (optional)', form), 'USD');
		await type(field('How many?', form), '100');
		expect(noField(/^Price/, form)).toBe(true);
		await press('Save holding', form);

		await waitFor(async () => {
			expectAmount(textOf(rowOf(await holdingsTable(), 'USD')), '100.00');
		});
		expect(backend.sent.map((write) => write.body)).toEqual([
			{ asset: 'USD', asset_name: 'US Dollar', quantity: '100', date: '2026-12-24' }
		]);
		expect(backend.main, 'nobody chose it').toBeNull();
	});
});

describe('choosing the main asset', () => {
	it('offers what is held, and nothing by itself', async () => {
		addHoldings();
		backend.addAsset('EUR', 'Euro'); // known, but not held
		await open('/accounts');

		const form = await openMainForm();
		const options = optionsOf(within(form).getByRole('combobox'));
		for (const option of ['US Dollar (USD)', 'Total Market ETF (VTI)', 'Something new…']) {
			expect(options).toContain(option);
		}
		expect(options).not.toContain('Euro (EUR)');
		expect(within(form).getByRole('combobox')).not.toHaveDisplayValue(/USD|VTI/);

		submitOf(form).click();
		await settle();
		expect(backend.sent).toEqual([]);
	});

	it.each([
		{
			chosen: 'US Dollar (USD)',
			symbol: 'USD',
			shows: ['$1,400.75', '$1,850.75', '−$450.00']
		},
		{
			chosen: 'Total Market ETF (VTI)',
			symbol: 'VTI',
			shows: ['42.10 VTI']
		}
	])('values everything in $symbol once it is chosen', async ({ chosen, symbol, shows }) => {
		addHoldings();
		await open('/accounts');

		const form = await openMainForm();
		await choose(within(form).getByRole('combobox'), chosen);
		submitOf(form).click();

		expect(await screen.findByText('Net worth')).toBeVisible();
		for (const amount of shows) expectAmount(textOf(document.body), amount);
		expect(backend.sent).toEqual([{ method: 'PUT', path: '/api/book/main', body: { symbol } }]);
		await settle();
		expect(document.body).not.toHaveTextContent('Choose your main asset');
	});

	it.each([
		{ when: 'something is held', isEmpty: false },
		{ when: 'nothing is', isEmpty: true }
	])('takes something new when $when', async ({ isEmpty }) => {
		if (!isEmpty) addHoldings();
		await open('/accounts');

		const form = await openMainForm();
		for (const input of within(form).queryAllByRole('textbox')) expect(input).toHaveValue('');
		await fillInMain(form, 'EUR', 'Euro');
		submitOf(form).click();

		await waitFor(() => expect(backend.main).toBe('EUR'));
		expect(backend.sent).toEqual([
			{ method: 'PUT', path: '/api/book/main', body: { symbol: 'EUR', name: 'Euro' } }
		]);
		await settle();
		expect(document.body).not.toHaveTextContent('Choose your main asset');
		if (isEmpty) expect(document.body).toHaveTextContent('No accounts yet');
		else expect(textOutsideTables()).toContain('No price');
	});

	it.each([
		{ typed: 'usd', isThere: true, main: 'USD', called: 'US Dollar' },
		{ typed: 'eur', isThere: false, main: 'EUR', called: 'Euro' }
	])('ends up on $main when "$typed" is typed', async ({ typed, isThere, main, called }) => {
		if (isThere) addHoldings();
		await open('/accounts');
		const form = await openMainForm();
		await fillInMain(form, typed, called);
		submitOf(form).click();

		await waitFor(() => expect(backend.main).toBe(main));
		await settle();
		expect(backend.assets.filter(({ symbol }) => symbol.toUpperCase() === main)).toEqual([
			expect.objectContaining({ symbol: main, name: called })
		]);
		expect(document.body).not.toHaveTextContent('Choose your main asset');
		if (isThere) expectAmount(textOutsideTables(), '$1,400.75');
	});

	it('takes something new without a name', async () => {
		await open('/accounts');
		const form = await openMainForm();
		await fillInMain(form, 'EUR', '');
		submitOf(form).click();

		await waitFor(() => expect(backend.main).toBe('EUR'));
		expect(backend.sent.map((write) => write.body)).toEqual([{ symbol: 'EUR' }]);
	});

	it('needs the code of something new', async () => {
		await open('/accounts');
		const form = await openMainForm();
		await fillInMain(form, '', 'Euro');
		submitOf(form).click();

		await waitFor(async () => {
			expect(await findField('Code', form)).toHaveAttribute('aria-invalid', 'true');
		});
		await settle();
		expect(backend.sent).toEqual([]);
	});

	it.each([
		{
			why: 'the save fails',
			prepare: () => backend.failNext('PUT', /./, 'The database is locked'),
			reason: 'The database is locked'
		},
		{
			why: 'one was chosen elsewhere',
			prepare: () => void (backend.main = 'USD'),
			reason: 'USD is already the main asset'
		}
	])('keeps what was typed when $why', async ({ prepare, reason }) => {
		await open('/accounts');
		const form = await openMainForm();
		await fillInMain(form, 'EUR', 'Euro');
		prepare();
		submitOf(form).click();

		await findAlert(reason);
		expect(field('Code', form)).toHaveValue('EUR');
		expect(backend.saved).toEqual([]);
	});

	it('is only offered while there is none', async () => {
		backend.addDollar();
		await open('/accounts');

		expect(await screen.findByText('No accounts yet', { exact: false })).toBeVisible();
		expect(document.body).not.toHaveTextContent('Choose your main asset');
	});

	it('saves once when the button is pressed twice', async () => {
		await open('/accounts');
		const form = await openMainForm();
		await fillInMain(form, 'EUR', 'Euro');
		const release = backend.hold('PUT', /./);
		const button = submitOf(form);

		button.click();
		await settle();
		button.click();
		release();

		await waitFor(() => expect(backend.main).toBe('EUR'));
		await settle();
		expect(backend.sent).toHaveLength(1);
	});
});
