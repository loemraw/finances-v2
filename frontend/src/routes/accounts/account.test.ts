import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	expectAmount,
	expectFieldError,
	expectLeadsTo,
	expectOthers,
	expectSignDecides,
	field,
	findAlert,
	hrefOf,
	linkAbove,
	linksAbove,
	noField,
	NOT_QUANTITIES,
	open,
	outline,
	pathTo,
	press,
	rowOf,
	settle,
	SIGNED,
	statusText,
	textOf,
	textOutsideTables,
	type
} from './testing/harness';
import type { Entry } from './testing/fake-backend';

const NOV_15 = '2026-11-15';
const DEC_15 = '2026-12-15';
const TODAY = '2026-12-24'; // which is already the 25th in UTC
const CLOSED = '2026-03-01';

const holdingsTable = () => screen.findByRole('table', { name: 'Holdings' });
const historyTable = () => screen.findByRole('table', { name: 'History' });

/** What would start from the figures on the page, for an account with one entry for VTI. */
const FROM_THE_FIGURES = ['Update VTI', 'Add holding', 'Delete entry for Dec 15, 2026'];

/** That the page says it saved but shows old figures, and lets nothing start from them. */
async function expectOldFigures(): Promise<void> {
	await waitFor(() => expect(statusText()).toMatch(/couldn't refresh/i));
	expect(statusText()).toContain('Saved');
	expect(screen.queryByRole('alert')).toBeNull();
	for (const name of FROM_THE_FIGURES) {
		expect(screen.getByRole('button', { name }), name).toBeDisabled();
	}
	expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled();
}

/** That the page has its new figures, and works again. */
async function expectNewFigures(): Promise<void> {
	await waitFor(() => {
		for (const name of FROM_THE_FIGURES) {
			expect(screen.getByRole('button', { name }), name).toBeEnabled();
		}
	});
	expect(statusText()).not.toMatch(/couldn't refresh/i);
	expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
	expect(screen.queryByRole('alert')).toBeNull();
}

describe("an account's page", () => {
	it('shows the account, its total and each holding', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		const coin = backend.addAsset('BTC', 'Bitcoin');
		backend.addPrice(etf, '295', DEC_15);
		backend.addPrice(coin, '100', DEC_15);
		const account = backend.addAccount(
			{ name: 'Brokerage', bank: 'Vanguard', last4: '7732', kind: 'investments' },
			[
				[dollar, [DEC_15, '1850.75']],
				[etf, [DEC_15, '42.1']],
				[coin, [DEC_15, '0.123456789012345678']]
			]
		);

		await open(pathTo(account));

		expect(await screen.findByRole('heading', { level: 1, name: 'Brokerage' })).toBeVisible();
		const table = await holdingsTable();
		for (const words of ['Vanguard', '7732']) expect(textOutsideTables()).toContain(words);
		// 1850.75 + 12419.5 + 12.3456789012345678
		expectAmount(textOutsideTables(), '$14,282.60');

		const etfRow = textOf(rowOf(table, 'VTI'));
		for (const amount of ['42.1', '$295.00', '$12,419.50']) expectAmount(etfRow, amount);
		expectAmount(textOf(rowOf(table, 'BTC')), '0.123456789012345678');
		const cashRow = textOf(rowOf(table, 'USD'));
		for (const amount of ['1,850.75', '$1,850.75']) expectAmount(cashRow, amount);
		expect(cashRow).not.toContain('No price');
		expect(cashRow).not.toContain('$1.00');

		expectLeadsTo(linkAbove('All accounts'), '/accounts');
		expectLeadsTo(screen.getByRole('link', { name: 'Edit account' }), pathTo(account, '/edit'));
	});

	it('says what the total leaves out when something has no price', async () => {
		const dollar = backend.addDollar();
		const painting = backend.addAsset('Painting');
		const account = backend.addAccount({ name: 'Attic' }, [
			[dollar, [DEC_15, '100']],
			[painting, [DEC_15, '2']]
		]);

		await open(pathTo(account));

		expect(rowOf(await holdingsTable(), 'Painting')).toHaveTextContent('No price');
		expectAmount(textOutsideTables(), '$100.00');
		expect(textOutsideTables()).toContain('Painting');
		expect(textOutsideTables()).toMatch(/no price|without a price/i);
	});

	it('says "No price" for the total when nothing can be valued', async () => {
		backend.addDollar();
		const painting = backend.addAsset('Painting');
		const account = backend.addAccount({ name: 'Attic' }, [[painting, [DEC_15, '2']]]);

		await open(pathTo(account));

		await holdingsTable();
		expect(textOutsideTables()).toContain('No price');
		expect(document.body).not.toHaveTextContent('$0.00');
	});

	it('does not ask for the price of something it holds none of', async () => {
		const dollar = backend.addDollar();
		const bike = backend.addAsset('Sold bike');
		const account = backend.addAccount({ name: 'Garage' }, [
			[dollar, [DEC_15, '10']],
			[bike, [NOV_15, '1'], [DEC_15, '0']]
		]);

		await open(pathTo(account));
		await press('Show 1 empty holding');

		const table = await holdingsTable();
		await waitFor(() => expect(rowOf(table, 'Sold bike')).toBeVisible());
		expect(textOf(document.body)).not.toMatch(/no price/i);
	});

	it('shows a small price with the digits that matter', async () => {
		backend.addDollar();
		const coin = backend.addAsset('DOG', 'Dogcoin');
		backend.addPrice(coin, '0.00001234', DEC_15);
		const account = backend.addAccount({ name: 'Wallet' }, [[coin, [DEC_15, '1000000']]]);

		await open(pathTo(account));

		const row = textOf(rowOf(await holdingsTable(), 'DOG'));
		expectAmount(row, '$0.00001234');
		expectAmount(row, '$12.34');
	});

	it('hides empty holdings until asked', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		const account = backend.addAccount({ name: 'Brokerage' }, [
			[dollar, [DEC_15, '100']],
			[etf, [NOV_15, '5'], [DEC_15, '0']]
		]);

		await open(pathTo(account));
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

		await open(pathTo(account));

		expect(rowOf(await holdingsTable(), 'USD')).toBeVisible();
		expect(screen.queryByRole('button', { name: /empty holding/ })).toBeNull();
	});

	it.each(['Assets:Nowhere', '20'])('says that account "%s" does not exist', async (id) => {
		backend.addDollar();
		backend.addAccount({ name: 'Everyday' });

		await open(pathTo(id));

		expect(
			await screen.findByRole('heading', { level: 1, name: 'Account not found' })
		).toBeVisible();
		expect(linksAbove()).toEqual([]);
		expect(screen.getAllByRole('link').map(hrefOf)).toContain('/accounts');
		expect(document.body).not.toHaveTextContent('Everyday');
	});

	it('only offers to unarchive an archived account', async () => {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Old savings', closed: CLOSED }, [
			[dollar, [NOV_15, '10'], [DEC_15, '20']]
		]);

		await open(pathTo(account, '?holding=USD'));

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
		expect(account.closed).toBeNull();
	});

	it('works like any other account once it is unarchived', async () => {
		backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		const account = backend.addAccount({ name: 'Old brokerage', closed: CLOSED }, [
			[etf, [DEC_15, '42.1']]
		]);
		await open(pathTo(account));

		await press('Unarchive');

		await screen.findByRole('button', { name: 'Add holding' });
		await settle();
		await expectNewFigures();
		await press('Add holding');
		await press('Cancel', await screen.findByRole('form', { name: 'Add holding' }));
		await press('Delete entry for Dec 15, 2026');
		await press('Keep entry');
		await press('Update VTI');
		const form = await screen.findByRole('form', { name: 'Update VTI' });
		await type(field('Quantity', form), '45');
		await press('Save', form);
		await waitFor(() => expect(backend.quantityOf(account, etf)).toBe('45'));
	});
});

describe('updating a holding', () => {
	/** An account holding VTI, last recorded and last priced on a day. */
	async function openVti(date = DEC_15) {
		backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		backend.addPrice(etf, '295', date);
		const account = backend.addAccount({ name: 'Brokerage', bank: 'Vanguard' }, [
			[etf, [date, '42.1']]
		]);
		await open(pathTo(account));
		await press('Update VTI');
		return { account, etf, form: await screen.findByRole('form', { name: 'Update VTI' }) };
	}

	/** An update of VTI as it must be sent: once, with all of it. */
	const update = (body: object) => ({
		method: 'POST',
		path: '/api/account/updates?id=Assets:Vanguard:Brokerage',
		body: { asset: 'VTI', date: TODAY, ...body }
	});

	/** Saves, and checks that this is all that was sent. */
	async function saveAndExpect(form: HTMLElement, expected: object): Promise<void> {
		await press('Save', form);
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
		expect(backend.sent).toEqual([expected]);
	}

	it('starts from the current figures, as of today', async () => {
		const { form } = await openVti();

		expect(field('Quantity', form)).toHaveValue('42.1');
		expect(field('Price of one (USD)', form)).toHaveValue('295');
		expect(field('As of', form)).toHaveValue(TODAY);
		expect(field('Note (optional)', form)).toHaveValue('');
	});

	it('records only the quantity when only the quantity is edited', async () => {
		const { form } = await openVti();
		await type(field('Quantity', form), '1,045');
		await type(field('Note (optional)', form), 'Bought more');

		await saveAndExpect(form, update({ quantity: '1045', note: 'Bought more' }));

		expectAmount(textOf(rowOf(await holdingsTable(), 'VTI')), '1,045');
		expect(await historyTable()).toHaveTextContent('Bought more');
		expect(statusText()).not.toBe('');
		expect(statusText()).not.toContain('newer');
	});

	it('records only the price when only the price is edited', async () => {
		const { form } = await openVti();
		await type(field('Price of one (USD)', form), '300.5');
		await type(field('Note (optional)', form), 'Close');

		await saveAndExpect(form, update({ price: '300.5', note: 'Close' }));

		expectAmount(textOf(rowOf(await holdingsTable(), 'VTI')), '$300.50');
	});

	it('records both as one change when both are edited', async () => {
		const { form } = await openVti();
		const before = backend.changes.length;
		await type(field('Quantity', form), '45');
		await type(field('Price of one (USD)', form), '300.5');
		await type(field('Note (optional)', form), 'Statement');

		await saveAndExpect(form, update({ quantity: '45', price: '300.5', note: 'Statement' }));
		expect(backend.changes).toHaveLength(before + 1);
	});

	it('confirms the quantity when nothing is edited', async () => {
		const { form } = await openVti();

		await saveAndExpect(form, update({ quantity: '42.1' }));
	});

	it('records the quantity too when the price and only its sign are changed', async () => {
		const { form } = await openVti();
		await type(field('Price of one (USD)', form), '300');
		await type(field('Quantity', form), '-42.1');

		await saveAndExpect(form, update({ quantity: '-42.1', price: '300' }));
	});

	it('has no price for the main asset', async () => {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Everyday' }, [[dollar, [DEC_15, '10']]]);
		await open(pathTo(account));

		await press('Update USD');
		const form = await screen.findByRole('form', { name: 'Update USD' });
		expect(field('Quantity', form)).toBeVisible();
		expect(noField(/^Price/, form)).toBe(true);
	});

	it.each([
		{ when: 'an earlier day', current: '2026-12-22', picked: '2026-12-23' },
		{ when: 'the day of the current figure', current: '2026-12-23', picked: '2026-12-23' },
		{ when: 'a day in summer', current: '2026-06-01', picked: '2026-07-01' }
	])('records an entry for $when, as it was picked', async ({ current, picked }) => {
		const { form } = await openVti(current);
		await type(field('Quantity', form), '45');
		await type(field('Price of one (USD)', form), '300');
		await type(field('As of', form), picked);

		await saveAndExpect(form, update({ quantity: '45', price: '300', date: picked }));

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
		expect(backend.saved.map((write) => write.body.date)).toEqual(['2026-11-01']);
		expectAmount(textOf(rowOf(await holdingsTable(), 'VTI')), stays);
	});

	it.each([
		['As of', '2026-12-25', "Choose a date that isn't in the future"],
		['Price of one (USD)', '', 'Enter a price'],
		['Price of one (USD)', '-5', 'Enter a number, like 1,850.75'],
		['Price of one (USD)', '\u22125', 'Enter a number, like 1,850.75'],
		['Quantity', '', 'Enter an amount'],
		['Quantity', '1,5', 'Enter a number, like 1,850.75'],
		...NOT_QUANTITIES.map((typed) => ['Quantity', typed, 'Enter a number, like 1,850.75'])
	] as [string, string, string][])('refuses "%s" of "%s"', async (label, value, message) => {
		const { form } = await openVti();
		await type(field(label, form), value);
		await press('Save', form);

		await expectFieldError(label, message, () => screen.getByRole('form', { name: 'Update VTI' }));
		await settle();
		expect(backend.sent).toEqual([]);
	});

	/** The update form of an account that holds dollars, with these entries. */
	async function openDollars(entries: Entry[]) {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Visa', kind: 'credit_card' }, [
			[dollar, ...entries]
		]);
		await open(pathTo(account));
		await press('Update USD');
		return screen.findByRole('form', { name: 'Update USD' });
	}

	const quantitiesSent = () => backend.sent.map((write) => write.body.quantity);

	it.each(SIGNED)('sends a quantity of "%s" as %s', async (typed, sent) => {
		const form = await openDollars([[DEC_15, '10']]);
		await type(field('Quantity', form), typed);
		await press('Save', form);

		await waitFor(() => expect(backend.saved).toHaveLength(1));
		expect(quantitiesSent()).toEqual([sent]);
	});

	it('lets the sign say what is owed, and says so for the main asset', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		const account = backend.addAccount({ name: 'Brokerage' }, [
			[dollar, [DEC_15, '10']],
			[etf, [DEC_15, '1']]
		]);
		await open(pathTo(account));

		await press('Update USD');
		const dollars = await screen.findByRole('form', { name: 'Update USD' });
		expectSignDecides(field('Quantity', dollars), 'with a hint');
		await press('Cancel', dollars);

		await press('Update VTI');
		const shares = await screen.findByRole('form', { name: 'Update VTI' });
		expectSignDecides(field('Quantity', shares), 'without');
	});

	const DEBT: Entry[] = [[DEC_15, '-450']];
	const PAID_OFF: Entry[] = [
		['2026-10-20', '-300'],
		[DEC_15, '0']
	];

	it.each<{ what: string; entries: Entry[]; shown: string; typed?: string; sent: string }>([
		{ what: 'a debt, not edited', entries: DEBT, shown: '-450', sent: '-450' },
		{
			what: 'a debt, with the sign taken away',
			entries: DEBT,
			shown: '-450',
			typed: '450',
			sent: '450'
		},
		{ what: 'a paid-off debt, not edited', entries: PAID_OFF, shown: '0', sent: '0' },
		// The debt it once was says nothing about what is typed now.
		{
			what: 'a paid-off debt, now money',
			entries: PAID_OFF,
			shown: '0',
			typed: '200',
			sent: '200'
		},
		{
			what: 'a paid-off debt, owed again',
			entries: PAID_OFF,
			shown: '0',
			typed: '-200',
			sent: '-200'
		}
	])(
		'shows the recorded sign and saves the typed one: $what',
		async ({ entries, shown, typed, sent }) => {
			const form = await openDollars(entries);
			expect(field('Quantity', form)).toHaveValue(shown);
			if (typed !== undefined) await type(field('Quantity', form), typed);
			await press('Save', form);

			await waitFor(() => expect(backend.saved).toHaveLength(1));
			expect(quantitiesSent()).toEqual([sent]);
			await waitFor(async () => {
				const row = textOf(rowOf(await holdingsTable(), 'USD'));
				expectAmount(row, `${sent.replace('-', '\u2212')}.00`);
			});
		}
	);

	it('saves all of it again after a failure, as it was corrected', async () => {
		const { form } = await openVti();
		await type(field('Quantity', form), '45');
		await type(field('Price of one (USD)', form), '300');
		await type(field('Note (optional)', form), 'Statement');
		await type(field('As of', form), '2026-12-20');
		backend.failNext('POST', /updates/, 'The database is locked');
		await press('Save', form);

		await findAlert('The database is locked');
		expect(statusText()).not.toMatch(/saved/i);
		const stillOpen = screen.getByRole('form', { name: 'Update VTI' });
		expect(field('Quantity', stillOpen)).toHaveValue('45');
		expect(field('Price of one (USD)', stillOpen)).toHaveValue('300');
		expect(field('Note (optional)', stillOpen)).toHaveValue('Statement');
		expect(field('As of', stillOpen)).toHaveValue('2026-12-20');

		await type(field('Quantity', stillOpen), '46');
		await press('Save', stillOpen);

		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
		expect(backend.saved).toEqual([
			update({ quantity: '46', price: '300', note: 'Statement', date: '2026-12-20' })
		]);
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('says that it was saved when the page cannot refresh afterwards', async () => {
		const { account, etf, form } = await openVti();
		await type(field('Quantity', form), '45');
		backend.offlineAfterSave = true;
		await press('Save', form);

		await waitFor(() => expect(statusText()).toMatch(/couldn't refresh/i));
		expect(statusText()).toContain('Saved');
		expect(screen.queryByRole('alert')).toBeNull();
		expect(backend.quantityOf(account, etf)).toBe('45');

		backend.offline = false;
		await press('Try again');

		await waitFor(async () => {
			expectAmount(textOf(rowOf(await holdingsTable(), 'VTI')), '45');
		});
		await waitFor(() => expect(statusText()).not.toMatch(/couldn't refresh/i));
		expect(screen.queryByRole('alert')).toBeNull();
		expect(backend.sent).toHaveLength(1);
	});

	it('starts nothing from old figures until a refresh works', async () => {
		const { form } = await openVti();
		await type(field('Quantity', form), '45');
		backend.offlineAfterSave = true;
		await press('Save', form);
		await expectOldFigures();
		expect(screen.queryByRole('form')).toBeNull();

		const readsBefore = backend.reads.length;
		await press('Try again');
		await waitFor(() => expect(backend.reads.length).toBeGreaterThan(readsBefore));
		await settle();
		await expectOldFigures();

		backend.offline = false;
		await press('Try again');
		await expectNewFigures();
		await press('Update VTI');
		const reopened = await screen.findByRole('form', { name: 'Update VTI' });
		expect(field('Quantity', reopened)).toHaveValue('45');
		expect(backend.sent).toHaveLength(1);
	});

	it('says so in the same way when only the history cannot refresh', async () => {
		const { form } = await openVti();
		await type(field('Quantity', form), '45');
		await settle();
		backend.failNext('GET', /register/, 'The database is locked');
		await press('Save', form);
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
		await expectOldFigures();

		await press('Try again');

		await waitFor(async () => expectAmount(textOf(await historyTable()), '45'));
		await waitFor(() => expect(statusText()).not.toMatch(/couldn't refresh/i));
		for (const name of ['Update VTI', 'Add holding', 'Delete entry for Dec 24, 2026']) {
			expect(screen.getByRole('button', { name }), name).toBeEnabled();
		}
		expect(backend.sent).toHaveLength(1);
	});

	it('stays open, with what was typed, when "Update" is pressed again', async () => {
		const { form } = await openVti();
		await type(field('Quantity', form), '45');

		await press('Update VTI');
		await settle();

		expect(field('Quantity', screen.getByRole('form', { name: 'Update VTI' }))).toHaveValue('45');
	});

	it('allows nothing else while it is saving', async () => {
		const dollar = backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		const bike = backend.addAsset('Sold bike');
		const account = backend.addAccount({ name: 'Brokerage' }, [
			[dollar, [DEC_15, '10']],
			[etf, [DEC_15, '42.1']],
			[bike, [DEC_15, '0']]
		]);
		await open(pathTo(account));
		await press('Update VTI');
		const form = await screen.findByRole('form', { name: 'Update VTI' });
		const release = backend.hold('POST', /updates/);
		backend.failNext('POST', /updates/, 'The database is locked');
		const save = within(form).getByRole('button', { name: 'Save' });
		const others = ['Cancel', 'Add holding', 'Update USD', 'Show 1 empty holding'];

		await press('Save', form);
		await settle();
		await expectOthers('disabled', save, others);
		expect(form).toHaveTextContent('Saving…');

		release();
		await findAlert('The database is locked');
		await expectOthers('enabled', save, others);
	});

	it('saves once when the button is pressed twice', async () => {
		const { form } = await openVti();
		const release = backend.hold('POST', /updates/);
		const button = within(form).getByRole('button', { name: 'Save' });

		button.click();
		await settle();
		button.click();
		release();

		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
		expect(backend.sent).toHaveLength(1);
	});

	it('opens from an "Add a price" link, and records only the price', async () => {
		const dollar = backend.addDollar();
		const painting = backend.addAsset('Painting');
		const account = backend.addAccount({ name: 'Attic' }, [
			[dollar, [DEC_15, '10']],
			[painting, [DEC_15, '1']]
		]);

		await open(pathTo(account, '?holding=Painting'));

		const form = await screen.findByRole('form', { name: 'Update Painting' });
		await type(field('Price of one (USD)', form), '800');
		await saveAndExpect(form, {
			method: 'POST',
			path: '/api/account/updates?id=Assets:Attic',
			body: { asset: 'Painting', price: '800', date: TODAY }
		});
	});

	it.each([
		{ form: 'Update VTI', first: 'Quantity', open: () => press('Update VTI') },
		{ form: 'Add holding', first: "What's in it?", open: () => press('Add holding') }
	])('puts the focus in the first field of $form', async ({ form, first, open }) => {
		await openVti();
		await press('Cancel');
		await waitFor(() => expect(screen.queryByRole('form')).toBeNull());

		await open();

		const opened = await screen.findByRole('form', { name: form });
		await waitFor(() => expect(field(first, opened)).toHaveFocus());
		await settle();
		expect(field(first, opened)).toHaveFocus();
	});

	it.each([
		{ what: 'the quantity', name: 'VTI', focused: 'Quantity' },
		{ what: 'the price if it has none', name: 'EUR', focused: 'Price of one (USD)' }
	])('puts the focus on $what from a link to the form', async ({ name, focused }) => {
		backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		backend.addPrice(etf, '295', DEC_15);
		const account = backend.addAccount({ name: 'Brokerage' }, [
			[etf, [DEC_15, '42.1']],
			[backend.addAsset('EUR', 'Euro'), [DEC_15, '100']]
		]);

		await open(pathTo(account, `?holding=${name}`));

		const form = await screen.findByRole('form', { name: `Update ${name}` });
		await waitFor(() => expect(field(focused, form)).toHaveFocus());
		await settle();
		expect(field(focused, form)).toHaveFocus();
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
