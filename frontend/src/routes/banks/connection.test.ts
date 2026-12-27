import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';
import {
	backend,
	banks,
	choose,
	destinations,
	field,
	findAlert,
	open,
	optionsOf,
	pathTo,
	press,
	settle,
	statusText,
	textOf
} from '../accounts/testing/harness';
import {
	ASKS_OWED,
	NOT_A_TOKEN,
	reasonOf,
	tokenFor,
	USED,
	type Problem
} from './testing/fake-banks';
import {
	addBanks,
	alertsIn,
	amountsIn,
	choices,
	chosen,
	connectForm,
	decide,
	expectNowhere,
	expectReason,
	HERE,
	LEAVE,
	linkTo,
	openBanks,
	PATIENCE,
	OWED,
	pathOf,
	picker,
	placeOf,
	section,
	submit,
	TWO_BANKS,
	typeToken,
	VANGUARD,
	WHICH
} from './testing/helpers';

const NOTHING = { added: 0, moves: 0, balances: 0 };
const TOKEN = tokenFor('https://bridge.example/simplefin/claim/MADE-UP-NEW');
const FIX = 'https://bridge.example/auth/login?for=chase&next=%2Faccounts';

const syncButton = (connection: string) =>
	within(section(connection)).getByRole('button', { name: 'Sync' });

describe('a connection', () => {
	it('says when it was synced, and what the bank says each account holds', async () => {
		const { books } = addBanks();
		await openBanks();

		expect(section(TWO_BANKS)).toHaveTextContent('Synced today, 3:04 PM');
		expect(section(VANGUARD)).toHaveTextContent('Not synced yet');
		const inPlace = (address: string, connection: string) =>
			amountsIn(textOf(placeOf(linkTo(address, section(connection)))));
		expect(inPlace(pathTo(books.everyday), TWO_BANKS)).toEqual(['1,234.56']);
		expect(inPlace(pathTo(books.rainyDay), TWO_BANKS)).toEqual(['8,000.10']);
		expect(inPlace(pathTo(books.cash), VANGUARD)).toEqual(['300.25']);
		expect(alertsIn(document.body)).toEqual([]);
		expect(backend.sent).toEqual([]);
	});
});

describe('syncing', () => {
	it('says that it is running, at the connection that syncs', async () => {
		const { twoBanks } = addBanks();
		await openBanks();
		const release = backend.hold('POST', /\/sync$/);
		await press('Sync', section(TWO_BANKS));

		const button = await within(section(TWO_BANKS)).findByRole('button', { name: 'Syncing…' });
		expect(button).toBeDisabled();
		expect(within(section(VANGUARD)).queryByRole('button', { name: 'Syncing…' })).toBeNull();
		button.click(); // which does nothing

		release();
		await waitFor(() => expect(syncButton(TWO_BANKS)).toBeEnabled());
		expect(backend.sent).toEqual([{ method: 'POST', path: pathOf(twoBanks, 'sync'), body: {} }]);
	});

	it.each([
		[{ added: 12, moves: 2, balances: 3 }, '12 new transactions, 2 moves, 3 balances'],
		[{ added: 1, moves: 1, balances: 1 }, '1 new transaction, 1 move, 1 balance'],
		[{ added: 1, moves: 0, balances: 3 }, '1 new transaction, 3 balances'],
		[{ added: 0, moves: 0, balances: 1 }, '1 balance'],
		[NOTHING, 'Nothing new']
	])('says what it brought: %o', async (found, words) => {
		addBanks();
		banks.next = found;
		await openBanks();
		await press('Sync', section(TWO_BANKS));

		await waitFor(() => expect(statusText()).toContain(words));
		const { added, moves, balances } = found;
		if (added === 0) expect(statusText()).not.toMatch(/transaction/);
		if (moves === 0) expect(statusText()).not.toMatch(/move/);
		if (balances === 0) expect(statusText()).not.toMatch(/balance/);
		if (added + moves + balances > 0) expect(statusText()).not.toContain('Nothing new');
	});

	it('shows the new balances and when it was, and leaves everything else as it is', async () => {
		const { books } = addBanks();
		banks.next = {
			...{ added: 2, moves: 0, balances: 0 },
			change: ({ accounts }) => (accounts[0]!.balance = '-99.95')
		};
		await openBanks();
		await press('Sync', section(TWO_BANKS));

		const place = () => placeOf(linkTo(pathTo(books.everyday)));
		await waitFor(() => expect(amountsIn(textOf(place()))).toEqual(['-99.95']));
		expect(section(TWO_BANKS)).toHaveTextContent('Synced today, 9:30 PM');
		expect(section(VANGUARD)).toHaveTextContent('Not synced yet');
		expect(choices()).toEqual([LEAVE, LEAVE, LEAVE, LEAVE]);
	});

	const FAILURES: {
		what: string;
		reason: string;
		start: () => void;
		stop: () => void;
		/** Any other reason shows at once. */
		patience?: typeof PATIENCE;
	}[] = [
		...(['another sync is running', 'there were too many', 'SimpleFIN is silent'] as const).map(
			(what) => ({
				what,
				reason: reasonOf(what),
				start: () => (banks.obstacle = what),
				stop: () => (banks.obstacle = null)
			})
		),
		{
			what: "the app can't be reached",
			reason: "Couldn't reach the app",
			start: () => (backend.offline = true),
			stop: () => (backend.offline = false),
			patience: PATIENCE
		}
	];

	it.each(FAILURES)('says why it failed when $what, and works again', PATIENCE, async (failure) => {
		addBanks();
		await openBanks();
		await decide('Joint', HERE);
		failure.start();
		await press('Sync', section(TWO_BANKS));

		await waitFor(
			() => expect(alertsIn(section(TWO_BANKS)).map(textOf).join()).toContain(failure.reason),
			failure.patience
		);
		expect(alertsIn(document.body)).toHaveLength(1);
		for (const { place } of accountPlaces()) expect(alertsIn(place)).toEqual([]);
		expect(section(TWO_BANKS)).toHaveTextContent('Synced today, 3:04 PM');
		expect(statusText()).toBe('');
		expect(chosen(picker('Joint'))).toBe(HERE);

		failure.stop();
		await press('Sync', section(TWO_BANKS));
		await waitFor(() => expect(statusText()).toContain('Nothing new'));
		expect(alertsIn(document.body)).toEqual([]);
	});

	it('says that it worked when the page fails to refresh, and offers "Try again"', async () => {
		const { books } = addBanks();
		await openBanks();
		banks.next = {
			...{ added: 2, moves: 0, balances: 0 },
			change: ({ accounts }) => (accounts[0]!.balance = '99.95')
		};
		backend.offlineAfterSave = true;
		await press('Sync', section(TWO_BANKS));

		await waitFor(() => expect(statusText()).toMatch(/couldn't refresh/i));
		expect(statusText()).toMatch(/synced|2 new transactions|saved/i);
		expect(alertsIn(document.body)).toEqual([]);

		await press('Try again');
		await settle();
		expect(statusText()).toMatch(/couldn't refresh/i);

		backend.offline = backend.offlineAfterSave = false;
		await press('Try again');
		await waitFor(() => expect(statusText()).not.toMatch(/couldn't refresh/i));
		expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
		expect(amountsIn(textOf(placeOf(linkTo(pathTo(books.everyday)))))).toEqual(['99.95']);
		expect(backend.sent).toHaveLength(1);
	});

	it('takes nobody back who has left meanwhile', async () => {
		addBanks();
		await openBanks();
		const release = backend.hold('POST', /\/sync$/);
		await press('Sync', section(TWO_BANKS));
		await waitFor(() => expect(backend.sent).toHaveLength(1));
		await open('/accounts');
		release();
		await settle();

		expect(destinations).toEqual([]);
		expect(screen.getByRole('heading', { level: 1, name: 'Accounts' })).toBeVisible();
	});
});

/** The parts of the page about one account each, by the name in the books or at the bank. */
function accountPlaces(): { name: string; place: HTMLElement }[] {
	const linked = ['Assets:Chase:Everyday', 'Assets:Ally Bank:Rainy day', 'Assets:Vanguard:Cash'];
	const leftOut = ['Sapphire', 'Joint', 'Roth IRA', 'Trust'];
	return [
		...linked.map((id) => ({ name: id, place: placeOf(linkTo(pathTo(id))) })),
		...leftOut.map((name) => ({ name, place: placeOf(picker(name)) }))
	];
}

/** Where each alert is: at an account, or else at a connection. */
function whereAlertsAre(): string[] {
	return alertsIn(document.body).map((alert) => {
		const at = accountPlaces().find(({ place }) => place.contains(alert));
		const around = [TWO_BANKS, VANGUARD].find((name) => section(name).contains(alert));
		return at?.name ?? around ?? 'nowhere';
	});
}

describe('a problem', () => {
	const LOGIN: Problem = { message: 'Chase needs you to log in again.', url: FIX };
	const PLACES: {
		what: string;
		at: string[];
		cause: (books: ReturnType<typeof addBanks>) => { problem: Problem | null }[];
	}[] = [
		{
			what: 'an account that is in',
			at: ['Assets:Ally Bank:Rainy day'],
			cause: ({ listed }) => [listed.savings]
		},
		{ what: 'an account that is left out', at: ['Joint'], cause: ({ listed }) => [listed.joint] },
		{
			what: 'every account of a bank',
			at: ['Assets:Chase:Everyday', 'Sapphire'],
			cause: ({ listed }) => [listed.checking, listed.sapphire]
		},
		{ what: 'a connection', at: [TWO_BANKS], cause: ({ twoBanks }) => [twoBanks] },
		{ what: 'another connection', at: [VANGUARD], cause: ({ vanguard }) => [vanguard] }
	];

	it.each(PLACES)('is shown at $what and nowhere else', async ({ at, cause }) => {
		for (const one of cause(addBanks())) one.problem = LOGIN;
		await openBanks();

		expect(whereAlertsAre().toSorted()).toEqual(at.toSorted());
		for (const alert of alertsIn(document.body)) {
			expect(alert).toHaveTextContent(LOGIN.message);
			const link = within(alert).getByRole('link', { name: 'Fix it at SimpleFIN' });
			expect(link).toHaveAttribute('href', FIX);
		}
		expect(screen.getAllByRole('link', { name: 'Fix it at SimpleFIN' })).toHaveLength(at.length);
	});

	it('has no link when there is nowhere to go', async () => {
		const { twoBanks, listed } = addBanks();
		twoBanks.problem = { message: 'The subscription ended.', url: null };
		listed.savings.problem = { message: "SimpleFIN doesn't list this any more.", url: null };
		await openBanks();

		expect(whereAlertsAre().toSorted()).toEqual(['Assets:Ally Bank:Rainy day', TWO_BANKS]);
		await findAlert('The subscription ended.');
		await findAlert("SimpleFIN doesn't list this any more.");
		expect(screen.queryByRole('link', { name: 'Fix it at SimpleFIN' })).toBeNull();
	});

	it('is all there is with a link to the account when its balance was never readable', async () => {
		const { books, listed } = addBanks();
		listed.savings.problem = { message: 'Its balance is no number.', url: null };
		listed.savings.isUnreadable = true;
		await openBanks();

		expect(whereAlertsAre()).toEqual(['Assets:Ally Bank:Rainy day']);
		const place = textOf(placeOf(linkTo(pathTo(books.rainyDay))));
		expect(place).toContain('Its balance is no number.');
		expect(place).not.toMatch(/\d|null|undefined|invalid|NaN|USD/i);
	});

	it('is plain text, whatever the bank writes', async () => {
		const { twoBanks, listed } = addBanks();
		const message = '<b>Log in</b> at <a href="https://evil.example">Chase</a> <img src="x">';
		twoBanks.problem = { message, url: null };
		listed.joint.problem = { message: `${message} again`, url: null };
		await openBanks();

		expect(alertsIn(document.body)).toHaveLength(2);
		for (const alert of alertsIn(document.body)) {
			expect(alert).toHaveTextContent(message);
			expect(alert.querySelector('b, a, img')).toBeNull();
		}
	});

	it('is shown once if it is about the whole connection, without older ones', async () => {
		const { twoBanks, listed } = addBanks();
		listed.checking.problem = LOGIN;
		listed.joint.problem = LOGIN;
		await openBanks();
		expect(alertsIn(document.body)).toHaveLength(2);

		const message = 'SimpleFIN is on holiday.';
		twoBanks.next = { ...NOTHING, ended: { message, url: null } };
		vi.setSystemTime(Date.now() + 60_000);
		await press('Sync', section(TWO_BANKS));
		await waitFor(() => expect(alertsIn(document.body).map(textOf)).toEqual([message]));
	});

	it('comes up in a sync next to what the other banks brought', async () => {
		addBanks();
		await openBanks();
		banks.next = {
			...{ added: 3, moves: 0, balances: 0 },
			change: ({ accounts }) => (accounts[0]!.problem = LOGIN)
		};
		await press('Sync', section(TWO_BANKS));

		await waitFor(() => expect(statusText()).toContain('3 new transactions'));
		expect(whereAlertsAre()).toEqual(['Assets:Chase:Everyday']);
	});

	it('goes away with the next sync that works', async () => {
		const { listed } = addBanks();
		listed.checking.problem = LOGIN;
		await openBanks();
		banks.next = { ...NOTHING, change: ({ accounts }) => (accounts[0]!.problem = null) };
		await press('Sync', section(TWO_BANKS));

		await waitFor(() => expect(alertsIn(document.body)).toEqual([]));
	});

	it('stays when SimpleFIN is silent, next to the reason for that', async () => {
		const { listed } = addBanks();
		listed.checking.problem = LOGIN;
		await openBanks();
		banks.obstacle = 'SimpleFIN is silent';
		await press('Sync', section(TWO_BANKS));

		await findAlert(reasonOf('SimpleFIN is silent'));
		expect(whereAlertsAre().toSorted()).toEqual(['Assets:Chase:Everyday', TWO_BANKS]);
	});

	it('is that the access ended, which a sync finds out', async () => {
		addBanks();
		await openBanks();
		const ended = { message: 'SimpleFIN took the access back.', url: null };
		banks.next = { ...NOTHING, ended };
		await press('Sync', section(TWO_BANKS));

		await findAlert(ended.message);
		await settle();
		expect(whereAlertsAre()).toEqual([TWO_BANKS]);
		expect(accountPlaces()).toHaveLength(7);
		// It didn't work, so nothing says that it did.
		expect(statusText()).toBe('');
		expect(section(TWO_BANKS)).toHaveTextContent('Synced today, 3:04 PM');
	});
});

describe('a card that is in, with a positive balance', () => {
	/** The books' Visa is Chase's Sapphire, which has 450.25. */
	function addCard(owed: boolean | null = null) {
		const all = addBanks();
		Object.assign(all.listed.sapphire, { account: all.books.visa, owed });
		return all;
	}
	const place = (all: ReturnType<typeof addBanks>) => placeOf(linkTo(pathTo(all.books.visa)));

	it.each([
		{ answer: 'Yes', owed: true, shown: '-450.25' },
		{ answer: 'No', owed: false, shown: '450.25' }
	])('waits until someone says whether it is owed: $answer', async ({ answer, owed, shown }) => {
		const all = addCard();
		await openBanks();
		expect(alertsIn(place(all)).map(textOf).join()).toContain(ASKS_OWED.message);
		expect(screen.getAllByRole('combobox', { name: OWED })).toHaveLength(1);
		expect(chosen(field(OWED, place(all)))).toBe('Choose…');
		expect(backend.sent).toEqual([]);

		await choose(field(OWED, place(all)), answer);
		await waitFor(() => expect(alertsIn(document.body)).toEqual([]));
		await settle();

		const { sapphire } = all.listed;
		expect(backend.sent).toHaveLength(1);
		expect(backend.sent[0]).toMatchObject({ method: 'PUT', body: { owed } });
		expect(sapphire.owed, 'the right one of the accounts').toBe(owed);
		expect(chosen(field(OWED, place(all)))).toBe(answer);
		// Its balance comes with the next sync, so until then the books have something else.
		expect(amountsIn(textOf(place(all)))).toEqual([shown, '0.00']);
	});

	it('can get another answer later', async () => {
		const all = addCard(true);
		await openBanks();
		expect(chosen(field(OWED, place(all)))).toBe('Yes');
		await choose(field(OWED, place(all)), 'No');

		await waitFor(() => expect(all.listed.sapphire.owed).toBe(false));
		await waitFor(() => expect(amountsIn(textOf(place(all)))[0]).toBe('450.25'));
		expect(chosen(field(OWED, place(all)))).toBe('No');
	});

	it.each(['The disk is full', "Couldn't reach the app"])(
		'does not look answered when that was not saved: %s',
		async (reason) => {
			const all = addCard();
			await openBanks();
			if (reason === 'The disk is full') backend.failNext('PUT', /./, reason);
			else backend.offline = true;
			await choose(field(OWED, place(all)), 'Yes');

			await waitFor(() => expect(textOf(place(all))).toContain(reason));
			await settle();
			expect(chosen(field(OWED, place(all)))).toBe('Choose…');
			expect(alertsIn(section(VANGUARD))).toEqual([]);

			backend.offline = false;
			await choose(field(OWED, place(all)), 'Yes');
			await waitFor(() => expect(all.listed.sapphire.owed).toBe(true));
			await waitFor(() => expect(textOf(place(all))).not.toContain(reason));
		}
	);

	it.each(['-450.25', '0'])('is no question when the bank has %s', async (balance) => {
		const all = addCard();
		all.listed.sapphire.balance = balance;
		await openBanks();

		linkTo(pathTo(all.books.visa));
		expect(screen.queryByRole('combobox', { name: OWED })).toBeNull();
	});
});

describe('an account that is in', () => {
	const place = (all: ReturnType<typeof addBanks>) => placeOf(linkTo(pathTo(all.books.everyday)));

	it('says what the books have if the bank has something else, until a sync settles it', async () => {
		const all = addBanks();
		all.listed.checking.balance = '-99.95';
		await openBanks();
		expect(textOf(place(all))).toMatch(/Your books have \$?1,234\.56/);
		expect(textOf(placeOf(linkTo(pathTo(all.books.rainyDay))))).not.toContain('Your books');

		banks.next = { added: 1, moves: 0, balances: 0 };
		await press('Sync', section(TWO_BANKS));
		await waitFor(() => expect(textOf(place(all))).not.toContain('Your books'));
		expect(amountsIn(textOf(place(all)))).toEqual(['-99.95']);
	});
});

describe('using a new token', () => {
	const NAME = 'Use a new token';
	const form = () => within(section(TWO_BANKS)).getByRole('form', { name: NAME });
	const formIsClosed = () => expect(screen.queryByRole('form', { name: NAME })).toBeNull();

	async function openForm() {
		const all = addBanks();
		banks.tokens.add(TOKEN);
		all.twoBanks.problem = { message: 'SimpleFIN took the access back.', url: null };
		await openBanks();
		await press(NAME, section(TWO_BANKS));
		await waitFor(form);
		return all;
	}

	it('repairs that connection, which keeps its accounts', async () => {
		const { twoBanks, books } = await openForm();
		expect(field('Setup token', form())).toHaveValue('');
		expect(within(section(VANGUARD)).queryByRole('form', { name: NAME })).toBeNull();
		await typeToken(form(), TOKEN);
		await press('Use this token', form());

		await waitFor(formIsClosed);
		await waitFor(() => expect(alertsIn(document.body)).toEqual([]));
		expect(backend.sent).toEqual([
			{ method: 'PUT', path: pathOf(twoBanks, 'token'), body: { token: TOKEN } }
		]);
		linkTo(pathTo(books.everyday), section(TWO_BANKS));
		linkTo(pathTo(books.rainyDay), section(TWO_BANKS));
		expect(choices()).toEqual([LEAVE, LEAVE, LEAVE, LEAVE]);
	});

	it('never shows the token again', async () => {
		await openForm();
		await typeToken(form(), TOKEN);
		await press('Use this token', form());
		await waitFor(formIsClosed);
		await settle();
		expectNowhere(TOKEN);

		await press(NAME, section(TWO_BANKS));
		await waitFor(form);
		expect(field('Setup token', form())).toHaveValue('');
		expectNowhere(TOKEN);
	});

	it.each([
		{ why: 'was used', token: tokenFor('https://bridge.example/claim/OLD'), reason: USED },
		{ why: 'is none', token: 'my password', reason: NOT_A_TOKEN },
		{ why: "doesn't reach the app", token: TOKEN, reason: "Couldn't reach the app" }
	])('stays typed when the token $why, and can be sent again', async ({ token, reason }) => {
		await openForm();
		await typeToken(form(), token);
		backend.offline = token === TOKEN;
		await press('Use this token', form());

		await expectReason(form, reason);
		expect(field('Setup token', form())).toHaveValue(token);
		expect(section(TWO_BANKS)).toHaveTextContent('SimpleFIN took the access back.');
		expect(alertsIn(section(VANGUARD))).toEqual([]);

		backend.offline = false;
		await typeToken(form(), TOKEN);
		await press('Use this token', form());
		await waitFor(formIsClosed);
		await waitFor(() => expect(alertsIn(document.body)).toEqual([]));
	});

	it('is sent once, however often the button is pressed', async () => {
		await openForm();
		await typeToken(form(), TOKEN);
		const release = backend.hold('PUT', /token$/);
		await press('Use this token', form());
		await submit(form());
		await new Promise((resolve) => setTimeout(resolve, 20));
		release();
		await waitFor(formIsClosed);

		expect(backend.sent).toHaveLength(1);
	});

	it('can be left, which changes nothing', async () => {
		await openForm();
		await typeToken(form(), TOKEN);
		await press('Cancel', form());

		await waitFor(formIsClosed);
		await settle();
		expect(backend.sent).toEqual([]);
		expect(section(TWO_BANKS)).toHaveTextContent('SimpleFIN took the access back.');
	});

	it('is not sent again when the page fails to refresh', async () => {
		await openForm();
		await typeToken(form(), TOKEN);
		backend.offlineAfterSave = true;
		await press('Use this token', form());
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();

		expectNowhere(TOKEN);
		backend.offline = backend.offlineAfterSave = false;
		// The answer has all there is to show, so a page may not need to refresh.
		if (screen.queryByRole('button', { name: 'Try again' })) await press('Try again');
		await waitFor(() => expect(alertsIn(document.body)).toEqual([]));
		expect(backend.sent).toHaveLength(1);
	});
});

describe('disconnecting', () => {
	const isThere = (name: string) => screen.queryByRole('region', { name }) !== null;

	/** Asks to disconnect, and returns the question with its two answers. */
	async function ask(name = TWO_BANKS): Promise<HTMLElement> {
		await press('Disconnect', section(name));
		let question = await screen.findByRole('button', { name: 'Keep it' });
		while (!within(question).queryByRole('button', { name: 'Disconnect' })) {
			question = question.parentElement!;
		}
		return question;
	}

	it('asks first, and says what stays', async () => {
		addBanks();
		await openBanks();
		const staying = /accounts and transactions[^.]* stay/i;
		expect(textOf(document.body)).not.toMatch(staying);
		await ask();
		await settle();

		expect(backend.sent).toEqual([]);
		expect(textOf(document.body)).toMatch(staying);
	});

	it('changes nothing after "Keep it"', async () => {
		const { books } = addBanks();
		await openBanks();
		await press('Keep it', await ask());
		await waitFor(() => expect(screen.queryByRole('button', { name: 'Keep it' })).toBeNull());
		await settle();

		expect(backend.sent).toEqual([]);
		linkTo(pathTo(books.everyday), section(TWO_BANKS));
		within(section(TWO_BANKS)).getByRole('button', { name: 'Disconnect' });
	});

	it('takes away that connection and nothing else', async () => {
		const { twoBanks, books } = addBanks();
		await openBanks();
		await press('Disconnect', await ask());

		await waitFor(() => expect(isThere(TWO_BANKS)).toBe(false));
		await settle();
		expect(isThere(VANGUARD)).toBe(true);
		expect(backend.sent).toEqual([
			{ method: 'DELETE', path: `/api/connections/${twoBanks.id}`, body: {} }
		]);
		expect(backend.accounts).toContain(books.everyday);

		// Which are kept by hand from now on, so another bank can continue with them.
		const which = field(WHICH, await decide('Trust', HERE));
		expect(optionsOf(which).join()).toMatch(/Everyday/);
		expect(optionsOf(which).join()).toMatch(/Rainy day/);
		expect(optionsOf(which).join()).not.toMatch(/Cash/);
	});

	it('says when no bank is left', async () => {
		banks.addConnection([banks.accountAt('Citi', 'Double Cash', '1.00')]);
		await openBanks();
		await press('Disconnect', await ask('Citi'));

		await waitFor(() => expect(document.body).toHaveTextContent('No banks connected yet'));
		expect(isThere('Citi')).toBe(false);
	});

	it('starts with every account left out after connecting again', async () => {
		const { twoBanks, listed } = addBanks();
		await openBanks();
		await press('Disconnect', await ask());
		await waitFor(() => expect(isThere(TWO_BANKS)).toBe(false));

		banks.tokens.add(TOKEN);
		banks.listed = twoBanks.accounts.map((account) => ({ ...account, account: null }));
		const form = await connectForm();
		await typeToken(form, TOKEN);
		await press('Connect', form);
		await waitFor(() => expect(isThere(TWO_BANKS)).toBe(true));
		await settle();

		expect(choices(section(TWO_BANKS))).toEqual([LEAVE, LEAVE, LEAVE, LEAVE]);
		expect(chosen(picker(listed.checking.name))).toBe(LEAVE);
		expect(backend.sent).toHaveLength(2);
	});

	it.each([
		{ what: 'fails', reason: 'The disk is full' },
		{ what: "doesn't reach the app", reason: "Couldn't reach the app" }
	])('says why when it $what, and keeps the connection', async ({ reason }) => {
		addBanks();
		await openBanks();
		const question = await ask();
		if (reason === 'The disk is full') backend.failNext('DELETE', /connections/, reason);
		else backend.offline = true;
		await press('Disconnect', question);

		await findAlert(reason);
		expect(alertsIn(section(VANGUARD))).toEqual([]);
		expect(isThere(TWO_BANKS)).toBe(true);
		expect(banks.connections).toHaveLength(2);

		backend.offline = false;
		const keep = screen.queryByRole('button', { name: 'Keep it' });
		await press('Disconnect', keep ? question : await ask());
		await waitFor(() => expect(isThere(TWO_BANKS)).toBe(false));
	});
});
