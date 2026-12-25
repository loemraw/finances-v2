import { fireEvent, screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	canLeaveByCancel,
	choose,
	destinations,
	expectFieldError,
	expectSignDecides,
	field,
	findAlert,
	findField,
	linkAbove,
	noField,
	NOT_QUANTITIES,
	open,
	optionsOf,
	press,
	settle,
	SIGNED,
	textOf,
	type
} from './testing/harness';

const DEC_15 = '2026-12-15T12:00:00Z';

async function openForm(): Promise<void> {
	await open('/accounts/new');
	await findField('Name');
	await waitFor(() => expect(field("What's in it?")).toHaveDisplayValue(/US Dollar/));
}

async function expectOpened(name: string): Promise<void> {
	await waitFor(() => expect(destinations).toHaveLength(1));
	const account = backend.accounts.find((a) => a.name === name);
	expect(destinations).toEqual([`/accounts/${account?.id}`]);
}

describe('adding an account', () => {
	it('needs only a name and an amount', async () => {
		const dollar = backend.addDollar();
		await openForm();
		expect(screen.getByRole('heading', { level: 1, name: 'Add account' })).toBeVisible();
		expect(linkAbove('All accounts')).toHaveAttribute('href', '/accounts');
		expect(screen.getByRole('link', { name: 'Cancel' })).toHaveAttribute('href', '/accounts');

		await type(field('Name'), 'Everyday');
		await type(field('Balance'), '1850.75');
		await press('Add account');

		await expectOpened('Everyday');
		expect(backend.sent).toEqual([
			{
				method: 'POST',
				path: '/api/accounts',
				body: {
					name: 'Everyday',
					initial_holdings: [{ asset_id: dollar.id, quantity: '1850.75' }]
				}
			}
		]);
	});

	it('sends an amount that is owed as negative, with everything else that was filled in', async () => {
		const dollar = backend.addDollar();
		await openForm();

		await type(field('Name'), 'Visa');
		// Without any bank to choose from yet, it is only a text field.
		await type(screen.getByRole('textbox', { name: 'Bank (optional)' }), 'Chase');
		await type(field('Last 4 digits (optional)'), '9014');
		await type(field('Balance'), '-1,850.75');
		await press('Add account');

		await expectOpened('Visa');
		expect(backend.sent).toEqual([
			{
				method: 'POST',
				path: '/api/accounts',
				body: {
					name: 'Visa',
					institution_name: 'Chase',
					mask: '9014',
					initial_holdings: [{ asset_id: dollar.id, quantity: '-1850.75' }]
				}
			}
		]);
	});

	it.each(SIGNED)('sends a balance of "%s" as %s', async (typed, sent) => {
		const dollar = backend.addDollar();
		await openForm();
		await type(field('Name'), 'Everyday');
		await type(field('Balance'), typed);
		await press('Add account');

		await expectOpened('Everyday');
		expect(backend.sent.map((write) => write.body.initial_holdings)).toEqual([
			[{ asset_id: dollar.id, quantity: sent }]
		]);
	});

	it('lets the sign say what is owed, and says so for the main currency', async () => {
		backend.addDollar();
		backend.addAsset('Total Market ETF', 'VTI');
		await openForm();
		expectSignDecides(field('Balance'), 'with a hint');

		await choose(field("What's in it?"), 'Total Market ETF (VTI)');
		expectSignDecides(await findField('How many?'), 'without');
	});

	/** The form, when Chase, eTrade and Mercury have been used, with everything needed filled in. */
	async function openWithBanks(): Promise<HTMLElement> {
		backend.addDollar();
		for (const [name, bank] of [
			['Checking', 'Mercury'],
			['Visa', 'Chase'],
			['Cash', null],
			['Trading', 'eTrade'],
			['Sapphire', 'Chase']
		] as const) {
			backend.addAccount({ name, institution_name: bank });
		}
		await openForm();
		await type(field('Name'), 'Everyday');
		await type(field('Balance'), '10');
		await waitFor(() => optionsOf(field('Bank (optional)')));
		return field('Bank (optional)');
	}

	const savedBank = () => backend.accounts.find((a) => a.name === 'Everyday')?.institution_name;

	it('offers the banks already used, once each and in order', async () => {
		const bank = await openWithBanks();

		expect(optionsOf(bank)).toEqual(['No bank', 'Chase', 'eTrade', 'Mercury', 'Another bank…']);
		expect(bank).toHaveDisplayValue('No bank');
		expect(noField('Bank name')).toBe(true);
	});

	it('offers a bank that only an archived account uses', async () => {
		backend.addDollar();
		backend.addAccount({ name: 'Old savings', institution_name: 'Ally', status: 'archived' });
		await openForm();

		await waitFor(() => {
			expect(optionsOf(field('Bank (optional)'))).toEqual(['No bank', 'Ally', 'Another bank…']);
		});
	});

	it.each([
		['no bank, when none is chosen', null, null],
		['no bank, when that is chosen', 'No bank', null],
		['a bank already used, by its exact name', 'eTrade', 'eTrade']
	])('saves %s', async (_, choice, saved) => {
		const bank = await openWithBanks();
		if (choice === 'No bank') await choose(bank, 'Chase');
		if (choice !== null) await choose(bank, choice);
		expect(noField('Bank name')).toBe(true);
		await press('Add account');

		await expectOpened('Everyday');
		expect(savedBank()).toBe(saved);
	});

	it('asks for the name of another bank, and saves it', async () => {
		const bank = await openWithBanks();
		await choose(bank, 'Another bank…');
		await type(await findField('Bank name'), 'Wells Fargo');
		await press('Add account');

		await expectOpened('Everyday');
		expect(savedBank()).toBe('Wells Fargo');
	});

	it('forgets the name of another bank when "No bank" is chosen after all', async () => {
		const bank = await openWithBanks();
		await choose(bank, 'Another bank…');
		await type(await findField('Bank name'), 'Wells Fargo');
		await choose(bank, 'No bank');
		await waitFor(() => expect(noField('Bank name')).toBe(true));
		await press('Add account');

		await expectOpened('Everyday');
		expect(savedBank()).toBeNull();
	});

	it.each(['', ' '])('refuses "%s" as the name of another bank', async (name) => {
		const bank = await openWithBanks();
		await choose(bank, 'Another bank…');
		await type(await findField('Bank name'), name);
		await press('Add account');

		await expectFieldError('Bank name', "Enter the bank's name");
		await settle();
		expect(backend.sent).toEqual([]);
	});

	it('offers every asset, and fills in the current price', async () => {
		backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		backend.addAsset('12 Elm St');
		backend.addRate(etf, '295', DEC_15);
		await openForm();

		expect(optionsOf(field("What's in it?")).sort()).toEqual([
			'12 Elm St',
			'Something new…',
			'Total Market ETF (VTI)',
			'US Dollar (USD)'
		]);

		await choose(field("What's in it?"), '12 Elm St');
		expect(await findField('Price of one (USD, optional)')).toHaveValue('');

		await choose(field("What's in it?"), 'Total Market ETF (VTI)');
		await waitFor(() => expect(field('Price of one (USD, optional)')).toHaveValue('295'));
		await type(field('Name'), 'Brokerage');
		await type(field('How many?'), '42.1');
		await type(field('Price of one (USD, optional)'), '300');
		await press('Add account');

		await expectOpened('Brokerage');
		expect(backend.saved).toHaveLength(2);
		expect(backend.saved).toContainEqual({
			method: 'POST',
			path: `/api/assets/${etf.id}/rates`,
			body: { rate: '300' }
		});
		expect(backend.saved).toContainEqual({
			method: 'POST',
			path: '/api/accounts',
			body: { name: 'Brokerage', initial_holdings: [{ asset_id: etf.id, quantity: '42.1' }] }
		});
	});

	async function fillInBoat(): Promise<void> {
		await openForm();
		await type(field('Name'), 'Marina');
		await choose(field("What's in it?"), 'Something new…');
		await type(await findField('What is it?'), 'Boat');
		await type(field('Ticker (optional)'), 'BOAT');
		expect(field('How many?')).toHaveValue('1');
		await type(field('Price of one (USD, optional)'), '12,000');
	}

	const boatSteps = () => {
		const boat = backend.assets.find((asset) => asset.name === 'Boat');
		return [
			{ method: 'POST', path: '/api/assets', body: { name: 'Boat', symbol: 'BOAT' } },
			{ method: 'POST', path: `/api/assets/${boat?.id}/rates`, body: { rate: '12000' } },
			{
				method: 'POST',
				path: '/api/accounts',
				body: { name: 'Marina', initial_holdings: [{ asset_id: boat?.id, quantity: '1' }] }
			}
		];
	};

	it('sends something new as the asset, then its price, then the account', async () => {
		backend.addDollar();
		await fillInBoat();
		await press('Add account');

		await expectOpened('Marina');
		expect(backend.sent).toEqual(boatSteps());
	});

	it('sends no price for something new when it is left empty', async () => {
		backend.addDollar();
		await fillInBoat();
		await type(field('Price of one (USD, optional)'), '');
		await press('Add account');

		await expectOpened('Marina');
		const [asset, , account] = boatSteps();
		expect(backend.sent).toEqual([asset, account]);
	});

	it.each([
		['asset', /assets$/, 0],
		['price', /rates$/, 1],
		['account', /accounts$/, 2]
	])('carries on when saving the %s fails, repeating nothing', async (_, path, before) => {
		backend.addDollar();
		backend.failNext('POST', path, 'The database is locked');
		await fillInBoat();
		await press('Add account');

		await findAlert('The database is locked');
		expect(backend.saved).toHaveLength(before);
		expect(destinations).toEqual([]);
		expect(field('Name')).toHaveValue('Marina');
		expect(field('How many?')).toHaveValue('1');

		await press('Add account');

		await expectOpened('Marina');
		expect(backend.saved).toEqual(boatSteps());
	});

	it.each([
		['the price', '13,000', ['13000']],
		['the price, by clearing it', '', []]
	])('ends up with what was corrected after a failure: %s', async (_, price, saved) => {
		backend.addDollar();
		backend.failNext('POST', /accounts$/, 'The database is locked');
		await fillInBoat();
		await press('Add account');
		await findAlert('The database is locked');

		await type(field('Price of one (USD, optional)'), price);
		await press('Add account');

		await expectOpened('Marina');
		const boats = backend.assets.filter((asset) => asset.name === 'Boat');
		expect(boats).toHaveLength(1);
		expect(backend.pricesOf(boats[0]!)).toEqual(saved);
		expect(backend.accounts).toHaveLength(1);
		expect(backend.quantityOf(backend.accounts[0]!, boats[0]!)).toBe('1');
	});

	it.each([
		['price', /rates$/],
		['account', /accounts$/]
	])('ends up with the corrected name after the %s fails', async (_, path) => {
		backend.addDollar();
		backend.failNext('POST', path, 'The database is locked');
		await fillInBoat();
		await press('Add account');
		await findAlert('The database is locked');

		await type(field('What is it?'), 'Sailing boat');
		await type(field('Ticker (optional)'), 'SAIL');
		await press('Add account');

		await expectOpened('Marina');
		expect(backend.assets.map(({ name, symbol }) => [name, symbol])).toEqual([
			['US Dollar', 'USD'],
			['Sailing boat', 'SAIL']
		]);
		const boat = backend.assets[1]!;
		expect(backend.pricesOf(boat)).toEqual(['12000']);
		expect(backend.accounts).toHaveLength(1);
		expect(backend.quantityOf(backend.accounts[0]!, boat)).toBe('1');
	});

	/** The form, holding VTI, with its current price of 295 filled in. */
	async function fillInBrokerage() {
		backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		backend.addRate(etf, '295', DEC_15);
		await openForm();
		await type(field('Name'), 'Brokerage');
		await choose(field("What's in it?"), 'Total Market ETF (VTI)');
		await waitFor(() => expect(field('Price of one (USD, optional)')).toHaveValue('295'));
		await type(field('How many?'), '42.1');
		return etf;
	}

	it.each(['310', '295'])('leaves no trace of a wrong price corrected to %s', async (price) => {
		const etf = await fillInBrokerage();
		backend.failNext('POST', /accounts$/, 'The database is locked');
		await type(field('Price of one (USD, optional)'), '3000');
		await press('Add account');
		await findAlert('The database is locked');

		await type(field('Price of one (USD, optional)'), price);
		await press('Add account');

		await expectOpened('Brokerage');
		// Other accounts are valued with this price too.
		expect(backend.pricesOf(etf).at(-1)).toBe(price);
		expect(backend.pricesOf(etf)).not.toContain('3000');
		expect(backend.accounts).toHaveLength(1);
	});

	it('does not send a price that was filled in and not edited', async () => {
		const etf = await fillInBrokerage();
		await press('Add account');

		await expectOpened('Brokerage');
		expect(backend.sent.map((write) => write.path)).toEqual(['/api/accounts']);
		expect(backend.pricesOf(etf)).toEqual(['295']);
	});

	it('says that the price of an existing asset is used in every account', async () => {
		backend.addDollar();
		backend.addAsset('12 Elm St');
		await openForm();
		const shared = /every account/i;
		expect(textOf(document.body)).not.toMatch(shared);

		await choose(field("What's in it?"), '12 Elm St');
		await waitFor(() => expect(textOf(document.body)).toMatch(shared));

		await choose(field("What's in it?"), 'Something new…');
		await findField('What is it?');
		expect(field('Price of one (USD, optional)')).toBeVisible();
		expect(textOf(document.body)).not.toMatch(shared);
	});

	it('says that the price was saved when the account was not', async () => {
		await fillInBrokerage();
		await type(field('Price of one (USD, optional)'), '300');
		backend.failNext('POST', /accounts$/, 'The database is locked');
		await press('Add account');

		await findAlert("The price was saved, but the account wasn't");
		await findAlert('The database is locked');
	});

	it('does not claim that a price was saved when none was', async () => {
		await fillInBrokerage();
		backend.failNext('POST', /accounts$/, 'The database is locked');
		await press('Add account');

		await findAlert('The database is locked');
		expect(screen.getByRole('alert')).not.toHaveTextContent('price was saved');
	});

	it('cannot be cancelled while it is saving', async () => {
		backend.addDollar();
		await openForm();
		await type(field('Name'), 'Everyday');
		await type(field('Balance'), '10');
		const release = backend.hold('POST', /accounts$/);
		backend.failNext('POST', /accounts$/, 'The database is locked');
		expect(await canLeaveByCancel()).toBe(true);

		await press('Add account');
		await settle();
		expect(await canLeaveByCancel()).toBe(false);

		release();
		await findAlert('The database is locked');
		expect(await canLeaveByCancel()).toBe(true);
	});

	it('saves once when the button is pressed twice', async () => {
		backend.addDollar();
		await openForm();
		await type(field('Name'), 'Everyday');
		await type(field('Balance'), '10');
		const release = backend.hold('POST', /accounts$/);
		const button = screen.getByRole('button', { name: 'Add account' });

		await fireEvent.click(button);
		await fireEvent.click(button);
		release();

		await expectOpened('Everyday');
		await settle();
		expect(backend.sent).toHaveLength(1);
		expect(destinations).toHaveLength(1);
	});

	const NOT_A_NUMBER = 'Enter a number, like 1,850.75';

	it.each([
		['', 'Enter an amount'],
		['1,5', NOT_A_NUMBER],
		['1850,75', NOT_A_NUMBER],
		['12,34,567', NOT_A_NUMBER],
		['1.850,75', NOT_A_NUMBER],
		['ten', NOT_A_NUMBER],
		...NOT_QUANTITIES.map((amount) => [amount, NOT_A_NUMBER])
	] as [string, string][])(
		'refuses the amount "%s" without sending anything',
		async (amount, message) => {
			backend.addDollar();
			await openForm();
			await type(field('Name'), 'Everyday');
			await type(field('Balance'), amount);
			await press('Add account');

			await expectFieldError('Balance', message);
			expect(field('Balance')).toHaveValue(amount);
			await settle();
			expect(backend.sent).toEqual([]);
		}
	);

	it('points at every other field that needs correcting', async () => {
		backend.addDollar();
		await openForm();
		await type(field('Last 4 digits (optional)'), '12345');
		await choose(field("What's in it?"), 'Something new…');
		await type(await findField('Price of one (USD, optional)'), '-5');
		await press('Add account');

		await expectFieldError('Name', 'Enter a name');
		await expectFieldError('Last 4 digits (optional)', 'Enter only the last 4 digits');
		await expectFieldError('What is it?', 'Enter what it is');
		await expectFieldError('Price of one (USD, optional)', NOT_A_NUMBER);
		await settle();
		expect(backend.sent).toEqual([]);
	});

	it("keeps the form and shows the backend's own validation message", async () => {
		backend.addDollar();
		await openForm();
		await type(field('Name'), 'x'.repeat(121));
		await type(field('Balance'), '10');
		await press('Add account');

		await findAlert('name must be at most 120 characters');
		expect(screen.getByRole('alert')).not.toHaveTextContent('[object Object]');
		expect(field('Balance')).toHaveValue('10');
	});

	it('keeps the form when the app is unreachable', async () => {
		backend.addDollar();
		await openForm();
		await type(field('Name'), 'Everyday');
		await type(field('Balance'), '10');
		backend.offline = true;
		await press('Add account');

		await findAlert("Couldn't reach the app. Check that it's running, then try again.");
		expect(field('Name')).toHaveValue('Everyday');

		backend.offline = false;
		await press('Add account');
		await expectOpened('Everyday');
	});
});
