import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	choose,
	countAmount,
	expectAmount,
	expectFieldError,
	field,
	findAlert,
	findField,
	noField,
	open,
	outline,
	pick,
	press,
	rowOf,
	settle,
	statusText,
	textOf,
	textOutsideTables,
	type
} from './testing/harness';
import type { Entry } from './testing/fake-backend';

const NOV_15 = '2026-11-15T12:00:00Z';
const DEC_15 = '2026-12-15T12:00:00Z';

const holdingsTable = () => screen.findByRole('table', { name: 'Holdings' });
const historyTable = () => screen.findByRole('table', { name: 'History' });

describe("an account's page", () => {
	it('shows the account, its total and each holding', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		const coin = backend.addAsset('Bitcoin', 'BTC');
		backend.addRate(etf, '295', DEC_15);
		backend.addRate(coin, '100', DEC_15);
		const account = backend.addAccount(
			{
				name: 'Brokerage',
				institution_name: 'Vanguard',
				mask: '7732',
				notes: 'Opened with Sam'
			},
			[
				[dollar, [DEC_15, '1850.75']],
				[etf, [DEC_15, '42.1']],
				[coin, [DEC_15, '0.123456789012345678']]
			]
		);

		await open(`/accounts/${account.id}`);

		expect(await screen.findByRole('heading', { level: 1, name: 'Brokerage' })).toBeVisible();
		const table = await holdingsTable();
		for (const words of ['Vanguard', '7732', 'Opened with Sam']) {
			expect(textOutsideTables()).toContain(words);
		}
		// 1850.75 + 12419.5 + 12.3456789012345678
		expectAmount(textOutsideTables(), '$14,282.60');

		const etfRow = textOf(rowOf(table, 'VTI'));
		for (const amount of ['42.1', '$295.00', '$12,419.50']) expectAmount(etfRow, amount);
		expectAmount(textOf(rowOf(table, 'BTC')), '0.123456789012345678');
		const cashRow = textOf(rowOf(table, 'USD'));
		for (const amount of ['1,850.75', '$1,850.75']) expectAmount(cashRow, amount);
		expect(cashRow).not.toContain('No price');
		expect(cashRow).not.toContain('$1.00');

		expect(screen.getByRole('link', { name: 'All accounts' })).toHaveAttribute('href', '/accounts');
		expect(screen.getByRole('link', { name: 'Edit account' })).toHaveAttribute(
			'href',
			`/accounts/${account.id}/edit`
		);
	});

	it('says what the total leaves out when something has no price', async () => {
		const dollar = backend.addDollar();
		const painting = backend.addAsset('Painting');
		const account = backend.addAccount({ name: 'Attic' }, [
			[dollar, [DEC_15, '100']],
			[painting, [DEC_15, '2']]
		]);

		await open(`/accounts/${account.id}`);

		expect(rowOf(await holdingsTable(), 'Painting')).toHaveTextContent('No price');
		expectAmount(textOutsideTables(), '$100.00');
		expect(textOutsideTables()).toContain('Painting');
	});

	it('hides empty holdings until asked', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		const account = backend.addAccount({ name: 'Brokerage' }, [
			[dollar, [DEC_15, '100']],
			[etf, [NOV_15, '5'], [DEC_15, '0']]
		]);

		await open(`/accounts/${account.id}`);
		const table = await holdingsTable();
		expect(outline(table, ['USD', 'VTI'])).toEqual(['USD']);

		await press('Show 1 empty holding');
		await waitFor(() => expect(rowOf(table, 'VTI')).toBeVisible());

		await press('Hide empty holdings');
		await waitFor(() => expect(outline(table, ['VTI'])).toEqual([]));
	});

	it('shows empty holdings when there is nothing else', async () => {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Visa' }, [[dollar, [DEC_15, '0']]]);

		await open(`/accounts/${account.id}`);

		expect(rowOf(await holdingsTable(), 'USD')).toBeVisible();
		expect(screen.queryByRole('button', { name: /empty holding/ })).toBeNull();
	});

	it.each(['999', 'abc', '20abc'])('says that account "%s" does not exist', async (id) => {
		backend.addDollar();
		backend.addAccount({ name: 'Everyday' });

		await open(`/accounts/${id}`);

		expect(
			await screen.findByRole('heading', { level: 1, name: 'Account not found' })
		).toBeVisible();
		const links = screen.getAllByRole('link').map((link) => link.getAttribute('href'));
		expect(links).toContain('/accounts');
		expect(document.body).not.toHaveTextContent('Everyday');
	});

	it('only offers to unarchive an archived account', async () => {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Old savings', status: 'archived' }, [
			[dollar, [NOV_15, '10'], [DEC_15, '20']]
		]);

		await open(`/accounts/${account.id}?holding=${account.holdings[0]!.id}`);

		const unarchive = await screen.findByRole('button', { name: 'Unarchive' });
		await historyTable();
		await settle();
		expect(textOutsideTables()).toMatch(/archived/i);
		expect(screen.queryByRole('form')).toBeNull();
		expect(screen.queryByRole('link', { name: 'Edit account' })).toBeNull();
		const buttons = screen.getAllByRole('button').map((button) => button.textContent?.trim());
		expect(buttons.filter((name) => /add|update|delete/i.test(name ?? ''))).toEqual([]);

		unarchive.click();

		expect(await screen.findByRole('button', { name: 'Add holding' })).toBeVisible();
		expect(screen.queryByRole('button', { name: 'Unarchive' })).toBeNull();
		expect(account.status).toBe('active');
	});
});

describe('updating a holding', () => {
	/** An account holding VTI, last recorded and last priced at the times given. */
	async function openVti(quantityAt = DEC_15, priceAt = quantityAt) {
		backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		backend.addRate(etf, '295', priceAt);
		const account = backend.addAccount({ name: 'Brokerage' }, [[etf, [quantityAt, '42.1']]]);
		await open(`/accounts/${account.id}`);
		await press('Update VTI');
		return {
			account,
			etf,
			form: await screen.findByRole('form', { name: 'Update VTI' }),
			quantity: (body: object) => ({
				method: 'POST',
				path: `/api/accounts/${account.id}/holdings/${account.holdings[0]!.id}/snapshots`,
				body
			}),
			price: (body: object) => ({
				method: 'POST',
				path: `/api/assets/${etf.id}/rates`,
				body
			})
		};
	}

	/** Saves, and waits until what was sent is what was expected, in whichever order. */
	async function saveAndExpect(form: HTMLElement, expected: object[]): Promise<void> {
		await press('Save', form);
		await waitFor(() => expect(backend.saved).toHaveLength(expected.length));
		await settle();
		expect(backend.sent).toHaveLength(expected.length);
		for (const write of expected) expect(backend.sent).toContainEqual(write);
	}

	it('starts from the current figures, as of today', async () => {
		const { form } = await openVti();

		expect(field('Quantity', form)).toHaveValue('42.1');
		expect(field('Price of one (USD)', form)).toHaveValue('295');
		expect(field('As of', form)).toHaveValue('2026-12-24');
		expect(field('Note (optional)', form)).toHaveValue('');
		expect(within(form).getByRole('radio', { name: 'I own it' })).toBeChecked();
	});

	it('records only the quantity when only the quantity is edited', async () => {
		const { form, quantity } = await openVti();
		await type(field('Quantity', form), '1,045');
		await type(field('Note (optional)', form), 'Bought more');

		await saveAndExpect(form, [quantity({ quantity: '1045', note: 'Bought more' })]);

		expectAmount(textOf(rowOf(await holdingsTable(), 'VTI')), '1,045');
		expect(statusText()).not.toBe('');
		expect(statusText()).not.toContain('newer');
	});

	it('records only the price when only the price is edited', async () => {
		const { form, price } = await openVti();
		await type(field('Price of one (USD)', form), '300.5');
		await type(field('Note (optional)', form), 'Close');

		await saveAndExpect(form, [price({ rate: '300.5', note: 'Close' })]);

		expectAmount(textOf(rowOf(await holdingsTable(), 'VTI')), '$300.50');
	});

	it('records both, with the note on each, when both are edited', async () => {
		const { form, quantity, price } = await openVti();
		await type(field('Quantity', form), '45');
		await type(field('Price of one (USD)', form), '300.5');
		await type(field('Note (optional)', form), 'Statement');

		await saveAndExpect(form, [
			quantity({ quantity: '45', note: 'Statement' }),
			price({ rate: '300.5', note: 'Statement' })
		]);
	});

	it('confirms the quantity when nothing is edited', async () => {
		const { form, quantity } = await openVti();

		await saveAndExpect(form, [quantity({ quantity: '42.1' })]);
	});

	it('records the quantity too when the price and owing it are both changed', async () => {
		const { form, quantity, price } = await openVti();
		await type(field('Price of one (USD)', form), '300');
		await pick('I owe it', form);

		await saveAndExpect(form, [quantity({ quantity: '-42.1' }), price({ rate: '300' })]);
	});

	it('has no price for the main currency or an unknown one', async () => {
		const dollar = backend.addDollar();
		const unknown = backend.addAsset('Unknown Currency', null, true);
		const account = backend.addAccount({ name: 'Travel card' }, [
			[dollar, [DEC_15, '10']],
			[unknown, [DEC_15, '7']]
		]);
		await open(`/accounts/${account.id}`);

		for (const name of ['USD', 'Unknown Currency']) {
			await press(`Update ${name}`);
			const form = await screen.findByRole('form', { name: `Update ${name}` });
			expect(field('Quantity', form)).toBeVisible();
			expect(noField('Price of one (USD)', form)).toBe(true);
			await press('Cancel', form);
		}
	});

	it.each([
		{
			when: 'noon on an earlier day',
			current: '2026-12-22T22:00:00Z',
			picked: '2026-12-23',
			sent: '2026-12-23T17:00:00Z'
		},
		{
			when: 'noon in summer, an hour closer to UTC',
			current: '2026-06-01T12:00:00Z',
			picked: '2026-07-01',
			sent: '2026-07-01T16:00:00Z'
		},
		{
			when: 'noon on the day of the current figure, which was in the morning',
			current: '2026-12-23T14:00:00Z',
			picked: '2026-12-23',
			sent: '2026-12-23T17:00:00Z'
		},
		{
			when: 'the time of the current figure, later that day',
			current: '2026-12-23T22:00:05Z',
			picked: '2026-12-23',
			sent: '2026-12-23T22:00:05Z'
		},
		{
			when: 'the time of the current figure, late enough to be the next day in UTC',
			current: '2026-12-24T03:00:00Z',
			picked: '2026-12-23',
			sent: '2026-12-24T03:00:00Z'
		}
	])('dates an entry $when', async ({ current, picked, sent }) => {
		const { form, quantity, price } = await openVti(current);
		await type(field('Quantity', form), '45');
		await type(field('Price of one (USD)', form), '300');
		await type(field('As of', form), picked);

		await saveAndExpect(form, [
			quantity({ quantity: '45', as_of: sent }),
			price({ rate: '300', as_of: sent })
		]);

		// Either way this is now the current figure.
		const row = textOf(rowOf(await holdingsTable(), 'VTI'));
		expectAmount(row, '45');
		expectAmount(row, '$300.00');
		expect(statusText()).not.toContain('newer');
	});

	it.each([
		['Quantity', '40', '42.1'],
		['Price of one (USD)', '280', '$295.00']
	])('says so when a newer figure than the %s stays current', async (label, typed, stays) => {
		const { form } = await openVti();
		await type(field(label, form), typed);
		await type(field('As of', form), '2026-11-01');
		await press('Save', form);

		await waitFor(() => expect(statusText()).toMatch(/Saved for Nov 1, 2026\..*newer/s));
		expect(backend.saved.map((write) => write.body.as_of)).toEqual(['2026-11-01T17:00:00Z']);
		expectAmount(textOf(rowOf(await holdingsTable(), 'VTI')), stays);
	});

	it.each([
		['As of', '2026-12-25', "Choose a date that isn't in the future"],
		['Price of one (USD)', '', 'Enter a price'],
		['Price of one (USD)', '-5', 'Enter a number, like 1,850.75'],
		['Quantity', '', 'Enter an amount'],
		['Quantity', '-5', 'Leave out the minus sign and choose “I owe it” instead'],
		['Quantity', '1,5', 'Enter a number, like 1,850.75']
	])('refuses "%s" of "%s"', async (label, value, message) => {
		const { form } = await openVti();
		await type(field(label, form), value);
		await press('Save', form);

		await expectFieldError(label, message, () => screen.getByRole('form', { name: 'Update VTI' }));
		await settle();
		expect(backend.sent).toEqual([]);
	});

	it.each<{ what: string; entries: Entry[]; shown: string; radio: string; sent: string }>([
		{
			what: 'a debt',
			entries: [[DEC_15, '-450']],
			shown: '450',
			radio: 'I owe it',
			sent: '-450'
		},
		{
			what: 'a paid-off debt',
			entries: [
				['2026-10-15T12:00:00Z', '80'],
				['2026-10-20T12:00:00Z', '-300'],
				[NOV_15, '0'],
				[DEC_15, '0']
			],
			shown: '0',
			radio: 'I owe it',
			sent: '-200'
		},
		{
			what: 'something emptied that was owned last',
			entries: [
				['2026-10-15T12:00:00Z', '-300'],
				[NOV_15, '500'],
				[DEC_15, '0']
			],
			shown: '0',
			radio: 'I own it',
			sent: '200'
		}
	])('knows whether $what is owned or owed', async ({ entries, shown, radio, sent }) => {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Visa' }, [[dollar, ...entries]]);
		await open(`/accounts/${account.id}`);
		await press('Update USD');
		const form = await screen.findByRole('form', { name: 'Update USD' });

		expect(field('Quantity', form)).toHaveValue(shown);
		await waitFor(() => expect(within(form).getByRole('radio', { name: radio })).toBeChecked());
		if (shown === '0') await type(field('Quantity', form), '200');
		await press('Save', form);

		await waitFor(() => expect(backend.saved.map((write) => write.body.quantity)).toEqual([sent]));
	});

	it('sends only the price again when the quantity was saved without it', async () => {
		const { form, quantity, price } = await openVti();
		await type(field('Quantity', form), '45');
		await type(field('Price of one (USD)', form), '300');
		backend.failNext('POST', /rates$/, 'The database is locked');
		await press('Save', form);

		await findAlert("The quantity was saved, but the price wasn't");
		await findAlert('The database is locked');
		const stillOpen = screen.getByRole('form', { name: 'Update VTI' });
		expect(field('Price of one (USD)', stillOpen)).toHaveValue('300');
		expect(backend.saved).toEqual([quantity({ quantity: '45' })]);

		await press('Save', stillOpen);

		await waitFor(() => expect(backend.saved).toHaveLength(2));
		await settle();
		expect(backend.saved).toEqual([quantity({ quantity: '45' }), price({ rate: '300' })]);
	});

	it("keeps the form and shows the backend's reason for refusing", async () => {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Everyday', source: 'plaid' }, [
			[dollar, [DEC_15, '10']]
		]);
		await open(`/accounts/${account.id}`);
		await press('Update USD');
		await type(field('Quantity', await screen.findByRole('form', { name: 'Update USD' })), '12');
		await press('Save');

		await findAlert('is connected to Plaid, which keeps its holdings up to date');
		expect(field('Quantity', screen.getByRole('form', { name: 'Update USD' }))).toHaveValue('12');
	});

	it('saves once when the button is pressed twice', async () => {
		const { form } = await openVti();
		const release = backend.hold('POST', /snapshots$/);
		const button = within(form).getByRole('button', { name: 'Save' });

		button.click();
		await settle();
		button.click();
		release();

		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
		expect(backend.sent).toHaveLength(1);
	});

	it('opens from an "Add a price" link', async () => {
		const dollar = backend.addDollar();
		const painting = backend.addAsset('Painting');
		const account = backend.addAccount({ name: 'Attic' }, [
			[dollar, [DEC_15, '10']],
			[painting, [DEC_15, '1']]
		]);

		await open(`/accounts/${account.id}?holding=${account.holdings[1]!.id}`);

		const form = await screen.findByRole('form', { name: 'Update Painting' });
		await type(field('Price of one (USD)', form), '800');
		await saveAndExpect(form, [
			{ method: 'POST', path: `/api/assets/${painting.id}/rates`, body: { rate: '800' } }
		]);
	});

	it.each(['Cancel', 'Save'])('takes the focus, and gives it back on "%s"', async (close) => {
		const { form } = await openVti();
		await waitFor(() => expect(form).toContainElement(document.activeElement as HTMLElement));

		await press(close, form);

		await waitFor(() => expect(screen.queryByRole('form', { name: 'Update VTI' })).toBeNull());
		await settle();
		expect(screen.getByRole('button', { name: 'Update VTI' })).toHaveFocus();
		expect(backend.sent).toHaveLength(close === 'Save' ? 1 : 0);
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
		await type(await findField('How many?', form), '3');
		await pick('I owe it', form);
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

	it('carries on from where it stopped with something new', async () => {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Garage' }, [[dollar, [DEC_15, '1']]]);
		backend.failNext('POST', /holdings$/, 'The database is locked');

		const form = await openAddHolding(account.id);
		await choose(field("What's in it?", form), 'Something new…');
		await type(await findField('What is it?', form), 'Boat');
		await type(await findField('Price of one (USD, optional)', form), '12000');
		await press('Save holding', form);
		await findAlert('The database is locked');
		await press('Save holding');

		await waitFor(() => expect(account.holdings).toHaveLength(2));
		const boat = account.holdings[1]!.asset;
		expect(backend.saved).toEqual([
			{ method: 'POST', path: '/api/assets', body: { name: 'Boat' } },
			{ method: 'POST', path: `/api/assets/${boat.id}/rates`, body: { rate: '12000' } },
			{
				method: 'POST',
				path: `/api/accounts/${account.id}/holdings`,
				body: { asset_id: boat.id, quantity: '1' }
			}
		]);
	});
});

describe('history', () => {
	/** Dates in a table, in the order they are shown. */
	const dates = (table: HTMLElement) => textOf(table).match(/(Nov|Dec) \d+/g);

	it('lists who recorded what, newest first, and follows the holding last updated', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		const account = backend.addAccount({ name: 'Brokerage' }, [
			[dollar, [DEC_15, '10', 'Statement'], [NOV_15, '20', 'Opening balance']],
			[etf, [DEC_15, '42.1'], ['2026-11-20T12:00:00Z', '40.5', 'First buy']]
		]);
		await open(`/accounts/${account.id}`);

		const picker = await findField('Holding');
		await choose(picker, within(picker).getAllByRole('option').find(isDollar)!.textContent!.trim());
		await waitFor(async () => expect(await historyTable()).toHaveTextContent('Opening balance'));
		const table = await historyTable();
		expect([...new Set(dates(table))]).toEqual(['Dec 15', 'Nov 15']);
		const newest = rowOf(table, 'Dec 15');
		expectAmount(textOf(newest), '10');
		expect(newest).toHaveTextContent('You');
		expect(newest).toHaveTextContent('Statement');

		await press('Update VTI');
		const form = await screen.findByRole('form', { name: 'Update VTI' });
		await type(field('Quantity', form), '45');
		await press('Save', form);

		await waitFor(async () => {
			const followed = await historyTable();
			expect(followed).toHaveTextContent('First buy');
			expectAmount(textOf(followed), '45');
			expect([...new Set(dates(followed))]).toEqual(['Dec 24', 'Dec 15', 'Nov 20']);
		});
		expect(field('Holding')).toHaveDisplayValue(/VTI|Total Market ETF/);
	});

	const isDollar = (option: HTMLElement) => /US Dollar|USD/.test(option.textContent ?? '');

	it('names the bank for a connected account, without a picker for one holding', async () => {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Everyday', source: 'plaid' }, [
			[dollar, [DEC_15, '10']]
		]);
		await open(`/accounts/${account.id}`);

		await waitFor(async () => {
			expect(rowOf(await historyTable(), 'Dec 15')).toHaveTextContent('Bank');
		});
		expect(rowOf(await historyTable(), 'Dec 15')).not.toHaveTextContent('You');
		expect(noField('Holding')).toBe(true);
	});

	it('shows the newest 100 and says so', async () => {
		const dollar = backend.addDollar();
		const entries = Array.from({ length: 101 }, (_, index): Entry => [
			new Date(Date.UTC(2026, 6, 1 + index, 12)).toISOString().replace('.000', ''),
			String(5000 + index)
		]);
		const account = backend.addAccount({ name: 'Everyday' }, [[dollar, ...entries]]);
		await open(`/accounts/${account.id}`);

		await waitFor(async () => expectAmount(textOf(await historyTable()), '5,100'));
		const table = await historyTable();
		expectAmount(textOf(table), '5,001');
		expect(countAmount(textOf(table), '5,000')).toBe(0);
		expectAmount(textOutsideTables(), '100');
	});

	it.each<{ which: string; entries: Entry[]; delete: string; backTo: string }>([
		{
			which: 'the current entry',
			entries: [
				[NOV_15, '40.5'],
				[DEC_15, '42.1']
			],
			delete: 'Dec 15, 2026',
			backTo: '40.5'
		},
		{
			which: 'the only entry',
			entries: [[DEC_15, '42.1']],
			delete: 'Dec 15, 2026',
			backTo: '0'
		}
	])('asks before deleting $which and says what is left', async (scenario) => {
		backend.addDollar();
		const etf = backend.addAsset('Total Market ETF', 'VTI');
		const account = backend.addAccount({ name: 'Brokerage' }, [[etf, ...scenario.entries]]);
		const deleted = account.holdings[0]!.snapshots.at(-1)!;
		await open(`/accounts/${account.id}`);
		const ask = `Delete entry for ${scenario.delete}`;
		await screen.findByRole('button', { name: ask });
		const mentions = () => countAmount(textOf(document.body), scenario.backTo);
		const before = mentions();

		await press(ask);
		expect(await screen.findByRole('button', { name: 'Delete entry' })).toBeVisible();
		expect(mentions()).toBeGreaterThan(before);

		await press('Keep entry');
		await waitFor(() => expect(screen.queryByRole('button', { name: 'Keep entry' })).toBeNull());
		expect(mentions()).toBe(before);
		expect(backend.sent).toEqual([]);

		await press(ask);
		await press('Delete entry');

		await waitFor(() => expect(screen.queryByRole('button', { name: ask })).toBeNull());
		expect(backend.sent.map(({ method, path }) => `${method} ${path}`)).toEqual([
			`DELETE /api/accounts/${account.id}/holdings/${account.holdings[0]!.id}/snapshots/${deleted.id}`
		]);
		await waitFor(async () => {
			expectAmount(textOf(rowOf(await holdingsTable(), 'VTI')), scenario.backTo);
		});
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('does not say the quantity changes when an older entry is deleted', async () => {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Everyday' }, [
			[dollar, ['2026-10-15T12:00:00Z', '38.25'], [NOV_15, '40.5'], [DEC_15, '42.1']]
		]);
		await open(`/accounts/${account.id}`);
		await screen.findByRole('button', { name: 'Delete entry for Nov 15, 2026' });
		const before = countAmount(textOf(document.body), '38.25');

		await press('Delete entry for Nov 15, 2026');
		await screen.findByRole('button', { name: 'Keep entry' });
		expect(countAmount(textOf(document.body), '38.25')).toBe(before);

		await press('Delete entry');
		await waitFor(() => expect(account.holdings[0]!.snapshots).toHaveLength(2));
		expect(backend.quantityOf(account, dollar)).toBe('42.1');
	});
});
