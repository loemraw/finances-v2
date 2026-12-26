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
	pathTo,
	press,
	rowOf,
	settle,
	SIGNED,
	textOf,
	textOutsideTables,
	type
} from './testing/harness';
import type { StoredAccount } from './testing/fake-backend';

const DEC_15 = '2026-12-15';
const TODAY = '2026-12-24'; // which is already the 25th in UTC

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
		await open(pathTo(account));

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
		const account = backend.addAccount({ name: 'Old savings', closed: '2026-03-01' });
		await open(pathTo(account));

		await screen.findByRole('button', { name: 'Unarchive' });
		await settle();
		expect(document.body).toHaveTextContent(NOTHING);
		expectNoValue();
		expect(form()).toBeNull();
	});

	it('is not one whose holdings are all zero', async () => {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Visa' }, [[dollar, [DEC_15, '0']]]);
		await open(pathTo(account));

		await holdingsTable();
		await settle();
		expect(form()).toBeNull();
		expect(document.body).not.toHaveTextContent(NOTHING);
		expect(textOutsideTables()).toMatch(/\bvalue\b/i);
		expectAmount(textOutsideTables(), '$0.00');
	});
});

/** One save, which records what the account `Assets:<name>` holds. */
const update = (name: string, body: object) => ({
	method: 'POST',
	path: `/api/account/updates?id=Assets:${name}`,
	body: { date: TODAY, ...body }
});

describe('adding a holding', () => {
	async function openAddHolding(account: StoredAccount): Promise<HTMLElement> {
		await open(pathTo(account));
		await press('Add holding');
		return screen.findByRole('form', { name: 'Add holding' });
	}

	it('offers only what the account does not hold yet', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		backend.addAsset('LOAN', 'Loan');
		const account = backend.addAccount({ name: 'Brokerage' }, [
			[etf, [DEC_15, '1']],
			[dollar, [DEC_15, '0']]
		]);

		const form = await openAddHolding(account);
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

		await waitFor(async () => expect(rowOf(await holdingsTable(), 'LOAN')).toBeVisible());
		expect(backend.sent).toEqual([update('Brokerage', { asset: 'LOAN', quantity: '-3' })]);
	});

	it('lets the sign say what is owed, and says so for the main asset', async () => {
		backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		backend.addAsset('LOAN', 'Loan');
		const account = backend.addAccount({ name: 'Brokerage' }, [[etf, [DEC_15, '1']]]);
		const form = await openAddHolding(account);
		expectSignDecides(await findField('Balance', form), 'with a hint');

		await choose(field("What's in it?", form), 'Loan (LOAN)');
		expectSignDecides(await findField('How many?', form), 'without');
	});

	it.each(
		(['checking', 'loan'] as const).flatMap((kind) =>
			SIGNED.map(([typed, sent]) => ({ kind, typed, sent }))
		)
	)('sends a balance of "$typed" as $sent for a $kind account', async ({ kind, typed, sent }) => {
		backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		const account = backend.addAccount({ name: 'Money', kind }, [[etf, [DEC_15, '1']]]);
		const form = await openAddHolding(account);
		await waitFor(() => {
			expect(field("What's in it?", form)).toHaveDisplayValue('US Dollar (USD)');
		});
		await type(field('Balance', form), typed);
		await press('Save holding', form);

		await waitFor(() => expect(backend.saved).toHaveLength(1));
		expect(backend.sent.map((write) => write.body)).toEqual([
			{ asset: 'USD', quantity: sent, date: TODAY }
		]);
	});

	it('offers every asset, and fills in the current price', async () => {
		backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		backend.addAsset('12 Elm St');
		backend.addPrice(etf, '295', DEC_15);
		const account = backend.addAccount({ name: 'Brokerage' });
		const form = await openAddHolding(account);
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

		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
		expect(backend.sent).toEqual([
			update('Brokerage', { asset: 'VTI', quantity: '42.1', price: '300' })
		]);
	});

	/** The form, in an account with nothing in it, filled in with something new. */
	async function fillInBoat(): Promise<void> {
		backend.addDollar();
		const form = await openAddHolding(backend.addAccount({ name: 'Marina' }));
		await waitFor(() => {
			expect(field("What's in it?", form)).toHaveDisplayValue('US Dollar (USD)');
		});
		await choose(field("What's in it?", form), 'Something new…');
		await type(await findField('What is it?', form), 'Boat');
		await type(field('Ticker (optional)', form), 'BOAT');
		expect(field('How many?', form)).toHaveValue('1');
		await type(field('Price of one (USD, optional)', form), '12,000');
	}

	const BOAT = { asset: 'BOAT', asset_name: 'Boat', quantity: '1', price: '12000' };

	it.each<{ what: string; edit: () => Promise<void>; sent: object; calls: string }>([
		{
			what: 'with everything',
			edit: async () => {},
			sent: BOAT,
			calls: 'BOAT'
		},
		{
			what: 'without a price',
			edit: () => type(field('Price of one (USD, optional)'), ''),
			sent: { asset: 'BOAT', asset_name: 'Boat', quantity: '1' },
			calls: 'BOAT'
		},
		{
			what: 'without a ticker, under its own name',
			edit: () => type(field('Ticker (optional)'), ''),
			sent: { asset: 'Boat', quantity: '1', price: '12000' },
			calls: 'Boat'
		}
	])('sends something new $what in one save', async ({ edit, sent, calls }) => {
		await fillInBoat();
		await edit();
		await press('Save holding');

		await waitFor(async () => expect(rowOf(await holdingsTable(), calls)).toBeVisible());
		await settle();
		expect(backend.sent).toEqual([update('Marina', sent)]);
		expect(screen.getByRole('button', { name: `Update ${calls}` })).toBeEnabled();
	});

	it('saves what was corrected after a failure, and nothing from before', async () => {
		await fillInBoat();
		backend.failNext('POST', /updates/, 'The database is locked');
		await press('Save holding');

		await findAlert('The database is locked');
		expect(field('What is it?')).toHaveValue('Boat');
		expect(field('Ticker (optional)')).toHaveValue('BOAT');
		expect(field('How many?')).toHaveValue('1');
		expect(field('Price of one (USD, optional)')).toHaveValue('12,000');

		await type(field('What is it?'), 'Sailing boat');
		await type(field('Ticker (optional)'), 'SAIL');
		await type(field('Price of one (USD, optional)'), '13,000');
		await press('Save holding');

		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
		expect(backend.saved).toEqual([
			update('Marina', {
				asset: 'SAIL',
				asset_name: 'Sailing boat',
				quantity: '1',
				price: '13000'
			})
		]);
		expect(screen.queryByRole('alert')).toBeNull();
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
			const form = await openAddHolding(backend.addAccount({ name: 'Everyday' }));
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
		const detail = [{ type: 'value_error', loc: ['body', 'asset'], msg: 'asset is too long' }];
		backend.failNext('POST', /updates/, detail, 422);
		await press('Save holding');

		await findAlert('asset is too long');
		expect(screen.getByRole('alert')).not.toHaveTextContent('[object Object]');
		expect(field('Price of one (USD, optional)')).toHaveValue('12,000');
	});

	it('keeps the form when the app is unreachable', async () => {
		await fillInBoat();
		backend.offline = true;
		await press('Save holding');

		await findAlert("Couldn't reach the app. Check that it's running, then try again.");
		expect(field('What is it?')).toHaveValue('Boat');

		backend.offline = false;
		await press('Save holding');
		await waitFor(() => expect(backend.saved).toHaveLength(1));
	});

	it('adds one after the other, without offering again what was just added', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		backend.addAsset('LOAN', 'Loan');
		const account = backend.addAccount({ name: 'Brokerage' });
		let form = await openAddHolding(account);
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
	it('has to be told what is in it when the main asset is already held', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		backend.addPrice(etf, '295', DEC_15);
		const account = backend.addAccount({ name: 'Brokerage' }, [[dollar, [DEC_15, '10']]]);
		await open(pathTo(account));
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
		backend.addPrice(backend.addAsset('VTI', 'Total Market ETF'), '295', DEC_15);
		const account = backend.addAccount({ name: 'Brokerage' }, [[dollar, [DEC_15, '10']]]);
		await open(pathTo(account));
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
	async function openVti() {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		backend.addPrice(etf, '295', DEC_15);
		const account = backend.addAccount({ name: 'Brokerage' }, [[dollar, [DEC_15, '10']]]);
		await open(pathTo(account));
		await press('Add holding');
		const form = await screen.findByRole('form', { name: 'Add holding' });
		await choose(field("What's in it?", form), 'Total Market ETF (VTI)');
		await waitFor(() => expect(field('Price of one (USD, optional)', form)).not.toHaveValue(''));
		return { form };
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
		const { form } = await openVti();
		expect(field('Price of one (USD, optional)', form)).toHaveValue('295');
		await type(field('How many?', form), '3');
		await press('Save holding', form);

		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
		expect(backend.sent).toEqual([update('Brokerage', { asset: 'VTI', quantity: '3' })]);
	});

	it('allows nothing else while it is saving', async () => {
		const { form } = await openVti();
		await type(field('How many?', form), '3');
		const release = backend.hold('POST', /updates/);
		backend.failNext('POST', /updates/, 'The database is locked');
		const save = within(form).getByRole('button', { name: 'Save holding' });

		await press('Save holding', form);
		await settle();
		await expectOthers('disabled', save, ['Cancel', 'Update USD']);

		release();
		await findAlert('The database is locked');
		await expectOthers('enabled', save, ['Cancel', 'Update USD']);
	});

	it('saves once when the button is pressed twice', async () => {
		const { form } = await openVti();
		await type(field('How many?', form), '3');
		const release = backend.hold('POST', /updates/);
		const save = within(form).getByRole('button', { name: 'Save holding' });

		save.click();
		await settle();
		save.click();
		release();

		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
		expect(backend.sent).toHaveLength(1);
	});
});
