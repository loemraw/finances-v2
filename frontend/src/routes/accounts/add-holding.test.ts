import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	choose,
	countAmount,
	expectAmount,
	expectFieldError,
	expectOthers,
	expectSignDecides,
	field,
	findAlert,
	findField,
	NOT_QUANTITIES,
	open,
	optionsOf,
	press,
	rowOf,
	settle,
	SIGNED,
	textOf,
	textOutsideTables,
	type
} from './testing/harness';
import type { StoredAccount } from './testing/fake-backend';

const DEC_15 = '2026-12-15T12:00:00Z';

const holdingsTable = () => screen.findByRole('table', { name: 'Holdings' });

describe('an account with nothing in it', () => {
	const NOTHING = 'Nothing in this account yet.';
	const form = () => screen.queryByRole('form', { name: 'Add holding' });

	function expectNoValue(): void {
		const words = textOf(document.body);
		expect(words).not.toMatch(/\bvalue\b/i);
		expect(countAmount(words, '$0.00')).toBe(0);
	}

	it('says so and opens ready for a holding, which can be cancelled', async () => {
		backend.addDollar();
		const account = backend.addAccount({ name: 'Everyday' });
		await open(`/accounts/${account.id}`);

		await waitFor(() => expect(form()).toBeVisible());
		expect(document.body).toHaveTextContent(NOTHING);
		expectNoValue();
		await waitFor(() => expect(form()).toContainElement(document.activeElement as HTMLElement));

		await press('Cancel', form()!);
		await waitFor(() => expect(form()).toBeNull());
		await settle();
		expect(form()).toBeNull();
		expect(document.body).toHaveTextContent(NOTHING);
		expectNoValue();

		await press('Add holding');
		await waitFor(() => expect(form()).toBeVisible());
		expect(backend.sent).toEqual([]);
	});

	it('has only that to say when it is archived', async () => {
		backend.addDollar();
		const account = backend.addAccount({ name: 'Old savings', status: 'archived' });
		await open(`/accounts/${account.id}`);

		await screen.findByRole('button', { name: 'Unarchive' });
		await settle();
		expect(document.body).toHaveTextContent(NOTHING);
		expectNoValue();
		expect(form()).toBeNull();
	});

	it('is not one whose holdings are all zero', async () => {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Visa' }, [[dollar, [DEC_15, '0']]]);
		await open(`/accounts/${account.id}`);

		await holdingsTable();
		await settle();
		expect(form()).toBeNull();
		expect(document.body).not.toHaveTextContent(NOTHING);
		expect(textOutsideTables()).toMatch(/\bvalue\b/i);
		expectAmount(textOutsideTables(), '$0.00');
	});
});

describe('adding a holding', () => {
	async function openAddHolding(accountId: number): Promise<HTMLElement> {
		await open(`/accounts/${accountId}`);
		await press('Add holding');
		return screen.findByRole('form', { name: 'Add holding' });
	}

	it('offers only what the account does not hold yet', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		const loan = backend.addAsset('Loan', 'LOAN');
		const account = backend.addAccount({ name: 'Brokerage' }, [
			[etf, [DEC_15, '1']],
			[dollar, [DEC_15, '0']]
		]);

		const form = await openAddHolding(account.id);
		const what = field("What's in it?", form);
		for (const offered of ['Loan (LOAN)', 'Something new…']) {
			expect(await within(what).findByRole('option', { name: offered })).toBeInTheDocument();
		}
		for (const held of ['US Dollar (USD)', 'Total Market ETF (VTI)']) {
			expect(within(what).queryByRole('option', { name: held })).toBeNull();
		}

		await choose(what, 'Loan (LOAN)');
		await type(await findField('How many?', form), '-3');
		await press('Save holding', form);

		await waitFor(() => expect(backend.quantityOf(account, loan)).toBe('-3'));
		expect(backend.sent).toEqual([
			{
				method: 'POST',
				path: `/api/accounts/${account.id}/holdings`,
				body: { asset_id: loan.id, quantity: '-3' }
			}
		]);
		await waitFor(async () => expect(rowOf(await holdingsTable(), 'LOAN')).toBeVisible());
	});

	it('lets the sign say what is owed, and says so for the main currency', async () => {
		backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		backend.addAsset('Loan', 'LOAN');
		const account = backend.addAccount({ name: 'Brokerage' }, [[etf, [DEC_15, '1']]]);
		const form = await openAddHolding(account.id);
		expectSignDecides(await findField('Balance', form), 'with a hint');

		await choose(field("What's in it?", form), 'Loan (LOAN)');
		expectSignDecides(await findField('How many?', form), 'without');
	});

	it.each(SIGNED)('sends a balance of "%s" as %s', async (typed, sent) => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		backend.addAsset('Loan', 'LOAN');
		const account = backend.addAccount({ name: 'Brokerage' }, [[etf, [DEC_15, '1']]]);
		const form = await openAddHolding(account.id);
		await waitFor(() => {
			expect(field("What's in it?", form)).toHaveDisplayValue('US Dollar (USD)');
		});
		await type(field('Balance', form), typed);
		await press('Save holding', form);

		await waitFor(() => expect(account.holdings).toHaveLength(2));
		expect(backend.sent.map((write) => write.body)).toEqual([
			{ asset_id: dollar.id, quantity: sent }
		]);
	});

	it('offers every asset, and fills in the current price', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		const home = backend.addAsset('12 Elm St');
		backend.addRate(etf, '295', DEC_15);
		const account = backend.addAccount({ name: 'Brokerage' });
		const form = await openAddHolding(account.id);
		const what = field("What's in it?", form);
		await waitFor(() => expect(what).toHaveDisplayValue('US Dollar (USD)'));
		expect(optionsOf(what).sort()).toEqual([
			'12 Elm St',
			'Something new…',
			'Total Market ETF (VTI)',
			'US Dollar (USD)'
		]);

		await choose(what, '12 Elm St');
		expect(await findField('Price of one (USD, optional)', form)).toHaveValue('');
		await choose(what, 'Total Market ETF (VTI)');
		await waitFor(() => {
			expect(field('Price of one (USD, optional)', form)).toHaveValue('295');
		});
		await type(field('How many?', form), '42.1');
		await type(field('Price of one (USD, optional)', form), '300');
		await press('Save holding', form);

		await waitFor(() => expect(backend.saved).toHaveLength(2));
		expect(backend.saved).toContainEqual({
			method: 'POST',
			path: `/api/assets/${etf.id}/rates`,
			body: { rate: '300' }
		});
		expect(backend.saved).toContainEqual({
			method: 'POST',
			path: `/api/accounts/${account.id}/holdings`,
			body: { asset_id: etf.id, quantity: '42.1' }
		});
		expect(backend.pricesOf(home)).toEqual([]);
		expect(backend.quantityOf(account, dollar)).toBeUndefined();
	});

	/** The form, in an account with nothing in it, filled in with something new. */
	async function fillInBoat() {
		backend.addDollar();
		const account = backend.addAccount({ name: 'Marina' });
		const form = await openAddHolding(account.id);
		await waitFor(() => {
			expect(field("What's in it?", form)).toHaveDisplayValue('US Dollar (USD)');
		});
		await choose(field("What's in it?", form), 'Something new…');
		await type(await findField('What is it?', form), 'Boat');
		await type(field('Ticker (optional)', form), 'BOAT');
		expect(field('How many?', form)).toHaveValue('1');
		await type(field('Price of one (USD, optional)', form), '12,000');
		return account;
	}

	const boatSteps = (account: StoredAccount) => {
		const boat = backend.assets.find((asset) => asset.name === 'Boat');
		return [
			{ method: 'POST', path: '/api/assets', body: { name: 'Boat', symbol: 'BOAT' } },
			{ method: 'POST', path: `/api/assets/${boat?.id}/rates`, body: { rate: '12000' } },
			{
				method: 'POST',
				path: `/api/accounts/${account.id}/holdings`,
				body: { asset_id: boat?.id, quantity: '1' }
			}
		];
	};

	it('sends something new as the asset, then its price, then the holding', async () => {
		const account = await fillInBoat();
		await press('Save holding');

		await waitFor(() => expect(account.holdings).toHaveLength(1));
		expect(backend.sent).toEqual(boatSteps(account));
	});

	it('sends no price for something new when it is left empty', async () => {
		const account = await fillInBoat();
		await type(field('Price of one (USD, optional)'), '');
		await press('Save holding');

		await waitFor(() => expect(account.holdings).toHaveLength(1));
		const [asset, , holding] = boatSteps(account);
		expect(backend.sent).toEqual([asset, holding]);
	});

	it.each([
		['asset', /assets$/, 0],
		['price', /rates$/, 1],
		['holding', /holdings$/, 2]
	])('carries on when saving the %s fails, repeating nothing', async (_, path, before) => {
		const account = await fillInBoat();
		backend.failNext('POST', path, 'The database is locked');
		await press('Save holding');

		await findAlert('The database is locked');
		expect(backend.saved).toHaveLength(before);
		expect(field('What is it?')).toHaveValue('Boat');
		expect(field('How many?')).toHaveValue('1');

		await press('Save holding');

		await waitFor(() => expect(account.holdings).toHaveLength(1));
		await settle();
		expect(backend.saved).toEqual(boatSteps(account));
	});

	it.each([
		['the price', '13,000', ['13000']],
		['the price, by clearing it', '', []]
	])('ends up with what was corrected after a failure: %s', async (_, price, saved) => {
		const account = await fillInBoat();
		backend.failNext('POST', /holdings$/, 'The database is locked');
		await press('Save holding');
		await findAlert('The database is locked');

		await type(field('Price of one (USD, optional)'), price);
		await press('Save holding');

		await waitFor(() => expect(account.holdings).toHaveLength(1));
		await settle();
		const boats = backend.assets.filter((asset) => asset.name === 'Boat');
		expect(boats).toHaveLength(1);
		expect(backend.pricesOf(boats[0]!)).toEqual(saved);
		expect(backend.quantityOf(account, boats[0]!)).toBe('1');
	});

	it.each([
		['price', /rates$/],
		['holding', /holdings$/]
	])('ends up with the corrected name after the %s fails', async (_, path) => {
		const account = await fillInBoat();
		backend.failNext('POST', path, 'The database is locked');
		await press('Save holding');
		await findAlert('The database is locked');

		await type(field('What is it?'), 'Sailing boat');
		await type(field('Ticker (optional)'), 'SAIL');
		await press('Save holding');

		await waitFor(() => expect(account.holdings).toHaveLength(1));
		await settle();
		expect(backend.assets.map(({ name, symbol }) => [name, symbol])).toEqual([
			['US Dollar', 'USD'],
			['Sailing boat', 'SAIL']
		]);
		const boat = backend.assets[1]!;
		expect(backend.pricesOf(boat)).toEqual(['12000']);
		expect(backend.quantityOf(account, boat)).toBe('1');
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
		'refuses a balance of "%s" without sending anything',
		async (amount, message) => {
			backend.addDollar();
			const account = backend.addAccount({ name: 'Everyday' });
			const form = await openAddHolding(account.id);
			await type(await findField('Balance', form), amount);
			await press('Save holding', form);

			await expectFieldError('Balance', message, () => form);
			expect(field('Balance', form)).toHaveValue(amount);
			await settle();
			expect(backend.sent).toEqual([]);
		}
	);

	it('points at every other field that needs correcting', async () => {
		await fillInBoat();
		await type(field('What is it?'), '');
		await type(field('Price of one (USD, optional)'), '-5');
		await press('Save holding');

		await expectFieldError('What is it?', 'Enter what it is');
		await expectFieldError('Price of one (USD, optional)', NOT_A_NUMBER);
		await settle();
		expect(backend.sent).toEqual([]);
	});

	it("keeps the form and shows the backend's own validation message", async () => {
		await fillInBoat();
		await type(field('What is it?'), 'x'.repeat(121));
		await press('Save holding');

		await findAlert('name must be at most 120 characters');
		expect(screen.getByRole('alert')).not.toHaveTextContent('[object Object]');
		expect(field('Price of one (USD, optional)')).toHaveValue('12,000');
	});

	it('keeps the form when the app is unreachable', async () => {
		const account = await fillInBoat();
		backend.offline = true;
		await press('Save holding');

		await findAlert("Couldn't reach the app. Check that it's running, then try again.");
		expect(field('What is it?')).toHaveValue('Boat');

		backend.offline = false;
		await press('Save holding');
		await waitFor(() => expect(account.holdings).toHaveLength(1));
	});

	it('adds one after the other, without offering again what was just added', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		backend.addAsset('Loan', 'LOAN');
		const account = backend.addAccount({ name: 'Brokerage' });
		let form = await openAddHolding(account.id);
		await type(await findField('Balance', form), '1850.75');
		await press('Save holding', form);
		await waitFor(async () => expect(rowOf(await holdingsTable(), 'USD')).toBeVisible());
		await settle();

		await press('Add holding');
		form = await screen.findByRole('form', { name: 'Add holding' });
		const what = field("What's in it?", form);
		await waitFor(() => {
			expect(
				optionsOf(what)
					.filter((option) => option !== 'Choose…')
					.sort()
			).toEqual(['Loan (LOAN)', 'Something new…', 'Total Market ETF (VTI)']);
		});
		await choose(what, 'Total Market ETF (VTI)');
		await type(await findField('How many?', form), '42.1');
		await press('Save holding', form);

		await waitFor(async () => expect(rowOf(await holdingsTable(), 'VTI')).toBeVisible());
		expect(backend.quantityOf(account, dollar)).toBe('1850.75');
		expect(backend.quantityOf(account, etf)).toBe('42.1');
		expect(backend.sent).toHaveLength(2);
	});
});

describe('adding a holding of an asset with a price', () => {
	it('has to be told what is in it when the main currency is already held', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		backend.addRate(etf, '295', DEC_15);
		const account = backend.addAccount({ name: 'Brokerage' }, [[dollar, [DEC_15, '10']]]);
		await open(`/accounts/${account.id}`);
		await press('Add holding');
		const form = await screen.findByRole('form', { name: 'Add holding' });
		await waitFor(() => expect(field("What's in it?", form)).toHaveDisplayValue('Choose…'));

		await press('Save holding', form);
		await expectFieldError("What's in it?", "Choose what's in it", () => form);
		await settle();
		expect(backend.sent).toEqual([]);

		await choose(field("What's in it?", form), 'Total Market ETF (VTI)');
		await waitFor(() => {
			expect(field('Price of one (USD, optional)', form)).toHaveValue('295');
		});
	});

	it.each([
		['keeps a count typed before choosing something new', '3', 'Something new…', '3'],
		['keeps a count typed before choosing VTI', '3', 'Total Market ETF (VTI)', '3'],
		['starts something new at one when no count was typed', null, 'Something new…', '1']
	])('%s', async (_, typed, choice, count) => {
		const dollar = backend.addDollar();
		backend.addRate(backend.addAsset('Total Market ETF', 'VTI'), '295', DEC_15);
		const account = backend.addAccount({ name: 'Brokerage' }, [[dollar, [DEC_15, '10']]]);
		await open(`/accounts/${account.id}`);
		await press('Add holding');
		const form = await screen.findByRole('form', { name: 'Add holding' });
		const what = field("What's in it?", form);
		await within(what).findByRole('option', { name: 'Total Market ETF (VTI)' });
		await settle();
		expect(what).toHaveDisplayValue('Choose…');
		if (typed !== null) await type(field('How many?', form), typed);

		await choose(what, choice);
		await settle();

		expect(what).toHaveDisplayValue(choice);
		expect(field('How many?', form)).toHaveValue(count);
	});

	it('says that the price is used in every account, but not for something new', async () => {
		const { form } = await openVti();
		expect(textOf(form)).toMatch(/every account/i);

		await choose(field("What's in it?", form), 'Something new…');
		await findField('What is it?', form);
		expect(field('Price of one (USD, optional)', form)).toBeVisible();
		expect(textOf(form)).not.toMatch(/every account/i);
	});

	/** The form, with VTI chosen and its current price of 295 filled in. */
	async function openVti(source = 'manual') {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		backend.addRate(etf, '295', DEC_15);
		const account = backend.addAccount({ name: 'Brokerage', source }, [[dollar, [DEC_15, '10']]]);
		await open(`/accounts/${account.id}`);
		return { account, etf, form: await chooseVti() };
	}

	async function chooseVti(): Promise<HTMLElement> {
		await press('Add holding');
		const form = await screen.findByRole('form', { name: 'Add holding' });
		await choose(field("What's in it?", form), 'Total Market ETF (VTI)');
		await waitFor(() => expect(field('Price of one (USD, optional)', form)).not.toHaveValue(''));
		return form;
	}

	it.each([
		...NOT_QUANTITIES.map((typed) => ['How many?', typed]),
		['Price of one (USD, optional)', '-5'],
		['Price of one (USD, optional)', '\u22125']
	] as [string, string][])('refuses "%s" of "%s"', async (label, typed) => {
		const { form } = await openVti();
		await type(field('How many?', form), '3');
		await type(field(label, form), typed);
		await press('Save holding', form);

		await expectFieldError(label, 'Enter a number, like 1,850.75', () => form);
		await settle();
		expect(backend.sent).toEqual([]);
	});

	it('does not send the price when it was not edited', async () => {
		const { account, etf, form } = await openVti();
		expect(field('Price of one (USD, optional)', form)).toHaveValue('295');
		await type(field('How many?', form), '3');
		await press('Save holding', form);

		await waitFor(() => expect(backend.quantityOf(account, etf)).toBe('3'));
		await settle();
		expect(backend.sent).toHaveLength(1);
		expect(backend.pricesOf(etf)).toEqual(['295']);
	});

	it('says that the price was saved when a connected account refuses the holding', async () => {
		const { account, etf, form } = await openVti('plaid');
		await type(field('How many?', form), '3');
		await type(field('Price of one (USD, optional)', form), '300');
		await press('Save holding', form);

		await findAlert("The price was saved, but the holding wasn't");
		await findAlert('is connected to Plaid, which keeps its holdings up to date');
		expect(account.holdings).toHaveLength(1);
		expect(backend.pricesOf(etf)).toEqual(['295', '300']);

		await press('Cancel', screen.getByRole('form', { name: 'Add holding' }));
		await waitFor(() => expect(screen.queryByRole('form', { name: 'Add holding' })).toBeNull());
		await settle();
		const reopened = await chooseVti();
		expect(field('Price of one (USD, optional)', reopened)).toHaveValue('300');
	});

	it.each(['310', '295'])('leaves no trace of a wrong price corrected to %s', async (price) => {
		const { account, etf, form } = await openVti();
		await type(field('How many?', form), '3');
		await type(field('Price of one (USD, optional)', form), '3000');
		backend.failNext('POST', /holdings$/, 'The database is locked');
		await press('Save holding', form);
		await findAlert('The database is locked');

		await type(field('Price of one (USD, optional)'), price);
		await press('Save holding');

		await waitFor(() => expect(backend.quantityOf(account, etf)).toBe('3'));
		await settle();
		// Other accounts are valued with this price too.
		expect(backend.pricesOf(etf).at(-1)).toBe(price);
		expect(backend.pricesOf(etf)).not.toContain('3000');
		expectAmount(textOf(rowOf(await holdingsTable(), 'VTI')), `$${price}.00`);
	});

	it('does not claim that a price was saved when none was', async () => {
		const { form } = await openVti();
		await type(field('How many?', form), '3');
		backend.failNext('POST', /holdings$/, 'The database is locked');
		await press('Save holding', form);

		await findAlert('The database is locked');
		expect(screen.getByRole('alert')).not.toHaveTextContent('price was saved');
	});

	it('allows nothing else while it is saving', async () => {
		const { form } = await openVti();
		await type(field('How many?', form), '3');
		const release = backend.hold('POST', /holdings$/);
		backend.failNext('POST', /holdings$/, 'The database is locked');
		const save = within(form).getByRole('button', { name: 'Save holding' });

		await press('Save holding', form);
		await settle();
		await expectOthers('disabled', save, ['Cancel', 'Update USD']);

		release();
		await findAlert('The database is locked');
		await expectOthers('enabled', save, ['Cancel', 'Update USD']);
	});

	it('saves something new once when the button is pressed twice', async () => {
		const { account, form } = await openVti();
		await choose(field("What's in it?", form), 'Something new…');
		await type(await findField('What is it?', form), 'Boat');
		await type(field('Price of one (USD, optional)', form), '12000');
		const release = backend.hold('POST', /assets$/);
		const save = within(form).getByRole('button', { name: 'Save holding' });

		save.click();
		await settle();
		save.click();
		release();

		await waitFor(() => expect(account.holdings).toHaveLength(2));
		await settle();
		expect(backend.assets.filter((asset) => asset.name === 'Boat')).toHaveLength(1);
		expect(backend.pricesOf(account.holdings[1]!.asset)).toEqual(['12000']);
		expect(backend.sent).toHaveLength(3);
	});
});
