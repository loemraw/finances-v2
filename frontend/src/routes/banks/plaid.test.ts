import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it } from 'vitest';
import {
	backend,
	banks,
	choose,
	field,
	noField,
	open,
	optionsOf,
	pathTo,
	press,
	settle,
	statusText,
	textOf,
	type
} from '../accounts/testing/harness';
import { NO_KEYS, TOO_LONG_AGO } from './testing/fake-banks';
import {
	ADD,
	addAs,
	addBanks,
	addPlaid,
	alertsIn,
	amountsIn,
	as,
	askedFor,
	atPlaid,
	bankIn,
	bringInForm,
	CHASE,
	choices,
	chosen,
	comeBack,
	connectForm,
	CONTINUE,
	decide,
	entered,
	expectReason,
	goToPlaid,
	HERE,
	KIND,
	LEAVE,
	linkTo,
	openBanks,
	OWED,
	pathOf,
	picker,
	placeOf,
	section,
	show,
	SINCE,
	timesAsked,
	TWO_BANKS,
	VANGUARD,
	WAITING,
	WHICH
} from './testing/helpers';

const CONNECT = 'Connect with Plaid';
const CONNECTED = 'Chase is connected. Choose what to bring in.';
const NOTHING = 'Nothing was connected.';
const LINK = { method: 'POST', path: '/api/connections/plaid/links', body: {} };

const form = () => screen.getByRole('form', { name: CONNECT });
const isThere = (name: string) => screen.queryAllByRole('region', { name }).length;
const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

beforeEach(() => show(true));

describe('connecting with Plaid', () => {
	it('says what happens, and leads to its page in a new tab', async () => {
		await openBanks();
		expect(backend.sent, 'only once someone wants to').toEqual([]);
		const link = await goToPlaid(CONNECT);

		expect(backend.sent).toEqual([LINK]);
		expect(form()).toContainElement(link);
		expect(link).toHaveAttribute('href', banks.links[0]!.url);
		expect(link).toHaveAttribute('target', '_blank');
		expect(link.rel).toMatch(/noreferrer|noopener/);
		expect(textOf(form())).toMatch(/password/i);
		expect(textOf(form())).toMatch(/\b10 connections\b/);
		expect(textOf(form())).toContain("This opens a new tab. Come back here when you're done.");
		expect(statusText()).not.toContain(WAITING);
		await fireEvent.click(link);
		await waitFor(() => expect(statusText()).toContain(WAITING));
	});

	it.each([
		{ what: 'the first bank', others: false },
		{ what: 'another bank', others: true }
	])('shows $what once they are done, with everything left out', async ({ others }) => {
		if (others) addBanks();
		await openBanks();
		await goToPlaid(CONNECT);
		banks.finishAtPlaid(Object.values(atPlaid()));
		await comeBack();

		await waitFor(() => expect(isThere(CHASE)).toBe(1));
		await waitFor(() => expect(statusText()).toContain(CONNECTED));
		expect(statusText()).not.toContain(WAITING);
		expect(screen.queryByRole('link', { name: CONTINUE })).toBeNull();
		expect(choices(section(CHASE))).toEqual([LEAVE, LEAVE, LEAVE]);
		expect(amountsIn(textOf(placeOf(picker('Plaid Card'))))).toEqual(['-410.75']);
		expect(section(CHASE)).toHaveTextContent('Nothing brought in yet');
		expect(section(CHASE).contains(document.activeElement), 'the focus is there').toBe(true);
		expect(document.body).not.toHaveTextContent('No banks connected yet');
		if (others) for (const name of [TWO_BANKS, VANGUARD]) expect(isThere(name)).toBe(1);
	});

	it('finds out by itself while the page is visible, and not while it is hidden', async () => {
		await openBanks();
		await goToPlaid(CONNECT);
		show(false);
		await settle();
		const before = timesAsked();
		banks.finishAtPlaid(Object.values(atPlaid()));
		await wait(3600);
		expect(timesAsked(), 'nobody looks').toBe(before);
		expect(isThere(CHASE)).toBe(0);

		banks.links[0]!.outcome = null;
		show(true);
		await settle();
		const asked = timesAsked();
		expect(asked, 'at once when someone is back').toBeGreaterThan(before);
		await wait(3600);
		expect(timesAsked() - asked, 'about every three seconds').toBeGreaterThanOrEqual(1);
		expect(timesAsked() - asked, 'about every three seconds').toBeLessThanOrEqual(2);

		banks.finishAtPlaid(Object.values(atPlaid()));
		await waitFor(() => expect(isThere(CHASE)).toBe(1), { timeout: 4500 });
	}, 20_000);

	it('asks for nothing again and again when nobody is at Plaid', async () => {
		addBanks();
		addPlaid();
		await openBanks();
		const before = timesAsked();
		expect(before).toBeLessThanOrEqual(1);
		await wait(3600);
		expect(timesAsked()).toBe(before);
	}, 15_000);

	it('shows the bank also after the page was loaded again', async () => {
		await openBanks();
		await goToPlaid(CONNECT);
		await open('/accounts');
		await settle();
		banks.finishAtPlaid(Object.values(atPlaid()));
		await openBanks();
		await waitFor(() => expect(isThere(CHASE)).toBe(1));
		expect(choices(section(CHASE))).toEqual([LEAVE, LEAVE, LEAVE]);
	});

	it('shows the bank also after "Cancel", which only closes the form', async () => {
		await openBanks();
		await goToPlaid(CONNECT);
		await press('Cancel', form());
		await waitFor(() => expect(screen.queryByRole('form', { name: CONNECT })).toBeNull());
		await settle();
		expect(document.body, 'the focus is not lost').not.toHaveFocus();
		expect(backend.sent).toEqual([LINK]);

		banks.finishAtPlaid(Object.values(atPlaid()));
		await comeBack();
		await waitFor(() => expect(isThere(CHASE)).toBe(1));
	});

	it('says that nothing was connected when they gave up, and goes on after all', async () => {
		await openBanks();
		await goToPlaid(CONNECT);
		banks.giveUpAtPlaid();
		await comeBack();
		await waitFor(() => expect(statusText()).toContain(NOTHING));
		expect(statusText()).not.toContain(WAITING);
		expect(alertsIn(document.body)).toEqual([]);

		// They still have the address.
		banks.finishAtPlaid(Object.values(atPlaid()));
		await comeBack();
		await waitFor(() => expect(isThere(CHASE)).toBe(1));
		expect(statusText()).not.toContain(NOTHING);
	});

	it('shows the bank once when they come back twice', async () => {
		await openBanks();
		await goToPlaid(CONNECT);
		banks.finishAtPlaid(Object.values(atPlaid()));
		const release = backend.hold('POST', /finish$/);
		show(false);
		show(true);
		show(false);
		show(true);
		release();
		await waitFor(() => expect(isThere(CHASE)).toBe(1));
		await comeBack();
		await comeBack();

		expect(isThere(CHASE)).toBe(1);
		expect(banks.connections).toHaveLength(1);
		expect(statusText()).not.toContain(NOTHING);
		expect(alertsIn(document.body)).toEqual([]);
	});

	it('shows the bank when another tab was told about it first', async () => {
		await openBanks();
		await goToPlaid(CONNECT);
		banks.links = [];
		addPlaid();
		await comeBack();
		await waitFor(() => expect(isThere(CHASE)).toBe(1));
		expect(statusText()).not.toContain(WAITING);
	});

	it('connects several banks one after the other', async () => {
		await openBanks();
		await goToPlaid(CONNECT);
		banks.finishAtPlaid([atPlaid().checking]);
		await comeBack();
		await waitFor(() => expect(isThere(CHASE)).toBe(1));

		const first = banks.connections[0];
		const link = await goToPlaid(CONNECT);
		expect(link).toHaveAttribute('href', banks.links.at(-1)!.url);
		banks.finishAtPlaid([banks.accountAt('Citi', 'Double Cash', '-1.00', { kind: 'credit_card' })]);
		await comeBack();
		await waitFor(() => expect(isThere('Citi')).toBe(1));
		expect(isThere(CHASE)).toBe(1);
		expect(banks.connections[0]).toBe(first);
		expect(statusText()).toContain('Citi is connected.');
	});

	it.each([
		{ what: "Plaid doesn't answer", reason: "Plaid didn't answer. Try again.", status: 502 },
		{ what: "it doesn't accept the keys", reason: "Plaid doesn't accept the keys.", status: 503 }
	])('says why when $what, and works again', async ({ reason, status }) => {
		await openBanks();
		backend.failNext('POST', /links$/, reason, status);
		await press(CONNECT);
		await waitFor(() => expect(alertsIn(document.body).map(textOf).join()).toContain(reason));
		expect(screen.queryByRole('link', { name: CONTINUE })).toBeNull();
		expect(statusText()).not.toContain(WAITING);

		if (screen.queryByRole('form', { name: CONNECT })) {
			const again = within(form()).queryByRole('button', { name: 'Try again' });
			await press(again ? 'Try again' : 'Cancel', form());
			if (!again) await press(CONNECT);
		} else await press(CONNECT);
		await screen.findByRole('link', { name: CONTINUE });
		expect(alertsIn(document.body)).toEqual([]);
	});

	it('goes on asking when that failed once', async () => {
		await openBanks();
		await goToPlaid(CONNECT);
		backend.failNext('POST', /finish$/, "Plaid didn't answer.", 502);
		await comeBack();
		screen.getByRole('link', { name: CONTINUE });
		banks.finishAtPlaid([atPlaid().checking]);
		await waitFor(() => expect(isThere(CHASE)).toBe(1), { timeout: 4500 });
		expect(alertsIn(document.body)).toEqual([]);
	}, 15_000);

	it('leaves what was filled in for another bank as it is', async () => {
		addBanks();
		await openBanks();
		await goToPlaid(CONNECT);
		await addAs('Joint', 'Savings');
		await type(field('Name', placeOf(picker('Joint'))), 'House fund');
		await type(field(SINCE, bringInForm(TWO_BANKS)), '2026-10-31');
		banks.finishAtPlaid([atPlaid().checking]);
		await comeBack();
		await waitFor(() => expect(isThere(CHASE)).toBe(1));

		expect(chosen(picker('Joint'))).toBe(ADD);
		expect(field('Name', placeOf(picker('Joint')))).toHaveValue('House fund');
		expect(chosen(field(KIND, placeOf(picker('Joint'))))).toBe('Savings');
		expect(field(SINCE, bringInForm(TWO_BANKS))).toHaveValue('2026-10-31');
	});
});

describe('the keys for Plaid', () => {
	/** What the page says about Plaid, on it or once someone wants to connect. */
	async function words(): Promise<string> {
		const button = screen.queryByRole<HTMLButtonElement>('button', { name: CONNECT });
		if (button && !button.disabled) await press(CONNECT);
		await settle();
		return textOf(document.body);
	}

	it('are asked for by the names of their settings when there are none', async () => {
		addBanks();
		banks.plaid.ready = false;
		await openBanks();
		const said = await words();
		expect(said).toContain('To use Plaid, this app needs your keys');
		expect(said).toContain('PLAID_CLIENT_ID_FILE');
		expect(said).toContain('PLAID_SECRET_FILE');
		expect(said).not.toContain(NO_KEYS);
		expect(screen.queryByRole('link', { name: CONTINUE })).toBeNull();
		expect(backend.sent).toEqual([]);
		expect(alertsIn(document.body)).toEqual([]);

		await press('Sync', section(TWO_BANKS));
		await waitFor(() => expect(statusText()).toContain('Nothing new'));
		await connectForm();
	});

	it('are said to be for test banks when they are', async () => {
		banks.plaid.sandbox = true;
		await openBanks();
		expect(await words()).toContain("These are Plaid's test banks, not real ones.");
	});

	it('are nothing to talk about otherwise', async () => {
		await openBanks();
		const said = await words();
		expect(said).not.toMatch(/test banks|needs your keys|PLAID_/);
	});
});

describe('an account that Plaid lists', () => {
	it('is filled in with what it is, and brought in like that', async () => {
		const { checking, card, ira } = atPlaid();
		const connection = addPlaid([checking, card, ira]);
		await openBanks();
		const expected = [
			{ at: checking, kind: 'Checking', sent: 'checking', last4: '0000' },
			{ at: card, kind: 'Credit card', sent: 'credit_card', last4: '3333' },
			{ at: ira, kind: 'Investments', sent: 'investments', last4: '5555' }
		];
		for (const { at, kind, last4 } of expected) {
			const place = await decide(at.name, ADD);
			expect(field('Name', place)).toHaveValue(at.name);
			expect(bankIn(place)).toBe(CHASE);
			expect(chosen(field(KIND, place)), at.name).toBe(kind);
			expect(field('Last 4 digits (optional)', place)).toHaveValue(last4);
		}
		expect(noField(OWED)).toBe(true);
		await press('Bring in', bringInForm(CHASE));

		await waitFor(() => linkTo(pathTo('Assets:Chase:Plaid IRA'), section(CHASE)));
		expect(askedFor()).toMatchObject({ path: pathOf(connection, 'accounts') });
		expect(askedFor().accounts).toEqual(
			expected.map(({ at, sent: kind, last4 }) =>
				as(at, { new: { name: at.name, bank: CHASE, kind, last4 } })
			)
		);
		const ofIra = placeOf(linkTo(pathTo('Assets:Chase:Plaid IRA')));
		expect(amountsIn(textOf(ofIra))).toEqual(['320.76']);
		expect(alertsIn(document.body)).toEqual([]);
	});

	it('has its digits in its name only when another one has the same name', async () => {
		const add = (bank: string, name: string, last4: string | null) =>
			banks.accountAt(bank, name, '1.00', { kind: 'checking', last4 });
		const first = add(CHASE, 'Checking', '1111');
		const second = add(CHASE, 'Checking', '2222');
		const alone = add(CHASE, 'Vacation', '3333');
		const connection = addPlaid([first, second, alone]);
		await openBanks();

		const names = ['Checking (1111)', 'Checking (2222)', 'Vacation'];
		for (const name of names) {
			const place = await decide(name, ADD);
			expect(field('Name', place)).toHaveValue(name);
		}
		expect(field('Last 4 digits (optional)', placeOf(picker('Vacation')))).toHaveValue('3333');
		await press('Bring in', bringInForm(CHASE));

		await waitFor(() => linkTo(pathTo('Assets:Chase:Vacation'), section(CHASE)));
		for (const name of names) linkTo(pathTo(`Assets:Chase:${name}`), section(CHASE));
		expect(alertsIn(document.body)).toEqual([]);
		expect(askedFor()).toMatchObject({ path: pathOf(connection, 'accounts') });
		expect(askedFor().accounts).toEqual(
			[first, second, alone].map(({ id }, index) =>
				expect.objectContaining({ id, new: expect.objectContaining({ name: names[index] }) })
			)
		);
	});

	it('can have the same name as another one without any digits', async () => {
		const twins = ['110.25', '220.50'].map((balance) =>
			banks.accountAt(CHASE, 'Checking', balance, { kind: 'checking' })
		);
		addPlaid(twins);
		await openBanks();
		const pickers = screen.getAllByRole('combobox', { name: /^Checking/ });
		expect(pickers.map((one) => amountsIn(textOf(placeOf(one))))).toEqual([['110.25'], ['220.50']]);
		expect(textOf(section(CHASE))).not.toMatch(/\(\)|null|undefined/);

		await choose(pickers[1]!, ADD);
		await settle();
		const place = placeOf(screen.getAllByRole('combobox', { name: /^Checking/ })[1]!);
		expect(field('Name', place)).toHaveValue('Checking');
		await type(field('Name', place), 'Second');
		await press('Bring in', bringInForm(CHASE));
		await waitFor(() => linkTo(pathTo('Assets:Chase:Second')));
		expect(askedFor().accounts).toEqual([expect.objectContaining({ id: twins[1]!.id })]);
	});

	it('can be said to be something else', async () => {
		const { checking } = atPlaid();
		addPlaid([checking]);
		await openBanks();
		const place = await decide(checking.name, ADD);
		await choose(field(KIND, place), 'Savings');
		await press('Bring in', bringInForm(CHASE));
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		expect(askedFor().accounts).toEqual([
			as(checking, { new: { name: checking.name, bank: CHASE, kind: 'savings', last4: '0000' } })
		]);
	});

	it('has to be told what it is when Plaid does not know either', async () => {
		addPlaid([banks.accountAt(CHASE, 'Plaid Something', '1.00')]);
		await openBanks();
		const place = await decide('Plaid Something', ADD);
		expect(chosen(field(KIND, place))).toBe('Choose…');
		expect(optionsOf(field(KIND, place))).toHaveLength(7);
		await press('Bring in', bringInForm(CHASE));
		await settle();
		expect(backend.sent).toEqual([]);
	});

	it.each(['new', 'here'])(
		'never asks what is owed, even if the card has credit: %s',
		async (way) => {
			const { books } = addBanks();
			const card = banks.accountAt('Citi', 'Plaid Card', '25.00', { kind: 'credit_card' });
			addPlaid([card]);
			await openBanks();
			const place = await decide('Plaid Card', way === 'new' ? ADD : HERE);
			if (way === 'here') await choose(field(WHICH, place), 'Visa');
			await settle();
			expect(noField(OWED)).toBe(true);
			await press('Bring in', bringInForm('Citi'));

			const account = way === 'new' ? 'Liabilities:Citi:Plaid Card' : books.visa.id;
			await waitFor(() => linkTo(pathTo(account), section('Citi')));
			expect(askedFor().accounts).toEqual([expect.not.objectContaining({ owed: true })]);
			await settle();
			expect(noField(OWED), 'nor afterwards').toBe(true);
		}
	);

	it('has only a reason when its currency is unknown', async () => {
		const problem = { message: 'Its currency has no code.', url: null };
		const odd = banks.accountAt(CHASE, 'Plaid Points', '1.00', { problem, isUnreadable: true });
		addPlaid([odd, atPlaid().checking]);
		await openBanks();
		expect(alertsIn(section(CHASE)).map(textOf).join()).toContain(problem.message);
		expect(screen.queryByRole('combobox', { name: /Points/ })).toBeNull();
		expect(choices(section(CHASE))).toEqual([LEAVE]);
	});

	it('cannot bring in more than 730 days', async () => {
		addPlaid([atPlaid().checking]);
		await openBanks();
		await decide('Plaid Checking', ADD);
		await type(field(SINCE, bringInForm(CHASE)), '2024-12-01');
		const before = entered();
		await press('Bring in', bringInForm(CHASE));
		await settle();

		expect(backend.saved).toEqual([]);
		// The page may say so itself, in words of its own.
		if (backend.sent.length > 0) await expectReason(() => bringInForm(CHASE), TOO_LONG_AGO);
		else expect(field(SINCE, bringInForm(CHASE))).toHaveAttribute('aria-invalid', 'true');
		expect(entered()).toEqual(before);

		await type(field(SINCE, bringInForm(CHASE)), '2024-12-25');
		await press('Bring in', bringInForm(CHASE));
		await waitFor(() => linkTo(pathTo('Assets:Chase:Plaid Checking')));
	});
});
