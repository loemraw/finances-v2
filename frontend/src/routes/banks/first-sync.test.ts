import { screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import {
	address,
	backend,
	banks,
	choose,
	field,
	open,
	pathTo,
	press,
	settle,
	statusText,
	textOf,
	type
} from '../accounts/testing/harness';
import { NO_HISTORY, TAKEN, type Problem, type StoredConnection } from './testing/fake-banks';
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
	bringInForm,
	CHASE,
	choices,
	chosen,
	decide,
	HERE,
	KIND,
	LEAVE,
	linkTo,
	NO_HISTORY_YET,
	openBanks,
	OWED,
	picker,
	placeOf,
	section,
	show,
	SINCE,
	TWO_BANKS,
	unfold,
	VANGUARD,
	WHICH
} from './testing/helpers';

/** An account comes in whole or not at all, and it can take minutes until it is whole. */

const REPAIR: Problem = { message: 'Ally Bank is being repaired.', url: null };
const HOLDINGS: Problem = { message: "Its holdings can't be read right now.", url: null };
const NOTHING = { added: 0, moves: 0, balances: 0 };

const bringIn = (name: string) => press('Bring in', bringInForm(name));
const names = () => backend.accounts.map(({ name }) => name);
const alertsAt = (name: string) =>
	alertsIn(placeOf(picker(name)))
		.map(textOf)
		.join();

/** Lets the next sync of a connection find a problem with some of its accounts. */
function failWith(connection: StoredConnection, problem: Problem, ...failing: string[]): void {
	connection.next = {
		...{ ...NOTHING, balances: 1 },
		change: ({ accounts }) => {
			for (const one of accounts) if (failing.includes(one.name)) one.problem = problem;
		}
	};
}

/** The bank's history doesn't come in time, which is about all of a connection. */
function failForLackOfHistory(connection: StoredConnection): void {
	failWith(connection, NO_HISTORY, 'Plaid Checking');
	const { change } = connection.next!;
	connection.next = {
		...NOTHING,
		change: (one) => {
			change?.(one);
			one.problem = NO_HISTORY;
		}
	};
}

beforeEach(() => show(true));

describe('an account whose first sync has a problem', () => {
	it('stays as it was filled in, while the others come in', async () => {
		const { twoBanks, listed } = addBanks();
		await openBanks();
		await addAs('Sapphire', 'Credit card');
		await choose(field(OWED, placeOf(picker('Sapphire'))), 'Yes');
		await addAs('Joint', 'Loan');
		const place = placeOf(picker('Joint'));
		await type(field('Name', place), 'House fund');
		await choose(field(OWED, place), 'No');
		await type(field(SINCE, bringInForm(TWO_BANKS)), '2026-10-31');
		failWith(twoBanks, REPAIR, 'Joint');
		await bringIn(TWO_BANKS);

		await waitFor(() => linkTo(pathTo('Liabilities:Chase:Sapphire'), section(TWO_BANKS)));
		await settle();
		expect(names()).toContain('Sapphire');
		expect(names()).not.toContain('House fund');
		expect(alertsAt('Joint')).toContain(REPAIR.message);
		expect(alertsIn(document.body)).toHaveLength(1);
		expect(chosen(picker('Joint'))).toBe(ADD);
		const still = placeOf(picker('Joint'));
		expect(field('Name', still)).toHaveValue('House fund');
		expect(chosen(field(KIND, still))).toBe('Loan');
		expect(chosen(field(OWED, still))).toBe('No');
		expect(field(SINCE, bringInForm(TWO_BANKS))).toHaveValue('2026-10-31');
		expect(statusText()).toContain('1 balance');

		// Which is all it takes to try again.
		await bringIn(TWO_BANKS);
		await waitFor(() => linkTo(pathTo('Liabilities:Ally Bank:House fund')));
		await settle();
		expect(askedFor()).toMatchObject({
			since: '2026-10-31',
			accounts: [
				as(listed.joint, {
					owed: false,
					new: { name: 'House fund', bank: 'Ally Bank', kind: 'loan' }
				})
			]
		});
		expect(alertsIn(document.body)).toEqual([]);
		expect(backend.sent).toHaveLength(2);
	});

	it('is not continued when it is here already', async () => {
		const { twoBanks, books } = addBanks();
		await openBanks();
		await choose(field(WHICH, await decide('Joint', HERE)), 'Wallet');
		failWith(twoBanks, REPAIR, 'Joint');
		await bringIn(TWO_BANKS);

		await waitFor(() => expect(alertsAt('Joint')).toContain(REPAIR.message));
		await settle();
		expect(chosen(picker('Joint'))).toBe(HERE);
		expect(chosen(field(WHICH, placeOf(picker('Joint'))))).toBe('Wallet');
		await bringIn(TWO_BANKS);
		await waitFor(() => linkTo(pathTo(books.wallet), section(TWO_BANKS)));
	});

	it('can still be left out', async () => {
		const { twoBanks } = addBanks();
		await openBanks();
		await addAs('Joint', 'Savings');
		failWith(twoBanks, REPAIR, 'Joint');
		await bringIn(TWO_BANKS);
		await waitFor(() => expect(alertsAt('Joint')).toContain(REPAIR.message));
		await decide('Joint', LEAVE);
		expect(within(bringInForm(TWO_BANKS)).getByRole('button', { name: 'Bring in' })).toBeDisabled();
	});

	it('leaves investments out rather than counting them as cash', async () => {
		const { checking, ira } = atPlaid();
		const connection = addPlaid([checking, ira]);
		await openBanks();
		await decide('Plaid Checking', ADD);
		await decide('Plaid IRA', ADD);
		failWith(connection, HOLDINGS, 'Plaid IRA');
		await bringIn(CHASE);

		await waitFor(() => linkTo(pathTo('Assets:Chase:Plaid Checking')));
		await settle();
		expect(alertsAt('Plaid IRA')).toContain(HOLDINGS.message);
		expect(names()).toEqual(['Plaid Checking']);
		expect(chosen(field(KIND, placeOf(picker('Plaid IRA'))))).toBe('Investments');

		await bringIn(CHASE);
		await waitFor(() => linkTo(pathTo('Assets:Chase:Plaid IRA')));
	});
});

describe('waiting for the history', { timeout: 15_000 }, () => {
	/** The page looks every few seconds. */
	const untilSaid = () =>
		waitFor(() => expect(section('Citi')).toHaveTextContent(NO_HISTORY_YET), { timeout: 5000 });

	/** Chase at Plaid next to two other connections, with an account that is being brought in. */
	async function fillIn() {
		const all = addBanks();
		const connection = addPlaid([
			banks.accountAt('Citi', 'Plaid Checking', '110.25', { kind: 'checking' }),
			banks.accountAt('Citi', 'Plaid Savings', '210.35', { kind: 'savings' })
		]);
		await openBanks();
		const place = await decide('Plaid Checking', ADD);
		await type(field('Name', place), 'Pocket money');
		await type(field(SINCE, bringInForm('Citi')), '2025-06-30');
		return { ...all, connection };
	}

	/** The same, and the app will wait for the bank, whatever becomes of the request. */
	async function startsWaiting() {
		const all = await fillIn();
		Object.assign(all.connection, { isSyncing: true, isWaiting: true });
		return all;
	}

	async function start() {
		const all = await fillIn();
		const release = backend.hold('POST', /\/accounts$/);
		await bringIn('Citi');
		expect(section('Citi')).toHaveTextContent('Bringing in…');
		Object.assign(all.connection, { isSyncing: true, isWaiting: true });
		await untilSaid();
		return { ...all, release };
	}

	it('is said at the bank for as long as it takes', async () => {
		const { release } = await start();
		const said = within(section('Citi')).getByText(NO_HISTORY_YET);
		const isAnnounced = said.closest('[role="status"], [aria-live="polite"]') !== null;
		expect(isAnnounced, 'also to a screen reader').toBe(true);
		for (const name of [TWO_BANKS, VANGUARD]) {
			expect(section(name)).not.toHaveTextContent(NO_HISTORY_YET);
		}
		await new Promise((resolve) => setTimeout(resolve, 1500));
		expect(section('Citi')).toHaveTextContent(NO_HISTORY_YET);

		release();
		await waitFor(() => linkTo(pathTo('Assets:Citi:Pocket money'), section('Citi')));
		await waitFor(() => expect(section('Citi')).not.toHaveTextContent(NO_HISTORY_YET));
		expect(backend.sent).toHaveLength(1);
	});

	it('lets everything else on the page go on', async () => {
		const { twoBanks, books, release } = await start();
		twoBanks.next = { ...NOTHING, added: 3 };
		await press('Sync', section(TWO_BANKS));
		await waitFor(() => expect(statusText()).toContain('3 new transactions'));

		backend.holdNoMore();
		await choose(field(WHICH, await decide('Trust', HERE)), 'Wallet');
		await bringIn(VANGUARD);
		await waitFor(() => linkTo(pathTo(books.wallet), section(VANGUARD)));
		await settle();
		expect(section('Citi'), 'and this one goes on waiting').toHaveTextContent(NO_HISTORY_YET);
		expect(field('Name', placeOf(picker('Plaid Checking')))).toHaveValue('Pocket money');
		expect(within(section('Citi')).getByRole('button', { name: 'Bring in' })).toBeDisabled();

		release();
		await waitFor(() => linkTo(pathTo('Assets:Citi:Pocket money'), section('Citi')));
		linkTo(pathTo(books.wallet), section(VANGUARD));
		expect(backend.sent).toHaveLength(3);
	});

	it('brings nothing in when it was not enough, and can be tried again', async () => {
		const { connection, release } = await start();
		const before = names();
		failForLackOfHistory(connection);
		release();

		await waitFor(() => expect(statusText()).toBe('Nothing was brought in.'));
		await settle();
		expect(alertsIn(document.body).map(textOf), 'once').toEqual([NO_HISTORY.message]);
		expect(section('Citi')).not.toHaveTextContent(NO_HISTORY_YET);
		expect(names()).toEqual(before);
		expect(choices(section('Citi'))).toEqual([ADD, LEAVE]);
		expect(field('Name', placeOf(picker('Plaid Checking')))).toHaveValue('Pocket money');
		expect(field(SINCE, bringInForm('Citi'))).toHaveValue('2025-06-30');
		expect(statusText()).not.toMatch(/new transaction|balance/);

		await bringIn('Citi');
		await waitFor(() => linkTo(pathTo('Assets:Citi:Pocket money')));
		expect(askedFor().since).toBe('2025-06-30');
		await waitFor(() => expect(alertsIn(document.body)).toEqual([]));
	});

	it('has every field and button off, and on again when it is over', async () => {
		const { release } = await start();
		const controls = () => [
			...within(section('Citi')).queryAllByRole('button'),
			...within(section('Citi')).queryAllByRole('combobox'),
			...within(section('Citi')).queryAllByRole('textbox'),
			field(SINCE, bringInForm('Citi'))
		];
		expect(controls().length).toBeGreaterThan(7);
		for (const control of controls()) expect(control).toBeDisabled();
		expect(section('Citi')).not.toHaveTextContent('Bringing in…');

		release();
		await waitFor(() => linkTo(pathTo('Assets:Citi:Pocket money')));
		await settle();
		await unfold();
		expect(field(SINCE, bringInForm('Citi'))).toBeEnabled();
		expect(within(section('Citi')).getByRole('button', { name: 'Sync' })).toBeEnabled();
	});

	it.each([
		{ how: 'with what came in', isEnough: true },
		{ how: 'with the reason if nothing did', isEnough: false }
	])(
		'is there after coming back, and then the result: $how',
		async ({ isEnough }) => {
			const { connection } = await start();
			await open('/accounts');
			await openBanks();
			expect(section('Citi')).toHaveTextContent(NO_HISTORY_YET);
			expect(picker('Plaid Checking')).toBeDisabled();
			expect(alertsIn(document.body)).toEqual([]);

			if (isEnough) {
				connection.accounts[0]!.account = backend.accounts[0]!;
				connection.next = { ...NOTHING, added: 12 };
			} else failForLackOfHistory(connection);
			banks.syncByItself(connection);

			const said = isEnough ? '12 new transactions' : 'Nothing was brought in.';
			await waitFor(() => expect(section('Citi')).toHaveTextContent(said), { timeout: 5000 });
			expect(section('Citi')).not.toHaveTextContent(NO_HISTORY_YET);
			expect(alertsIn(document.body).map(textOf)).toEqual(isEnough ? [] : [NO_HISTORY.message]);
			await unfold();
			expect(picker('Plaid Savings')).toBeEnabled();
		},
		15_000
	);

	/** Presses "Bring in", and the request breaks off after a while, as with some proxies. */
	async function breakOff(status: number) {
		const { connection } = await startsWaiting();
		backend.failNext('POST', /\/accounts$/, undefined, status);
		await bringIn('Citi');
		await untilSaid();
		expect(alertsIn(document.body)).toEqual([]);
		expect(within(section('Citi')).getByRole('button', { name: 'Bring in' })).toBeDisabled();
		return connection;
	}

	it.each([502, 504, 524])(
		'goes on when a proxy gives up on the answer with %i',
		async (status) => {
			const connection = await breakOff(status);
			const [account] = backend.accounts;
			connection.accounts[0]!.account = account!;
			connection.next = { ...NOTHING, added: 12 };
			banks.syncByItself(connection);

			await waitFor(() => expect(section('Citi')).toHaveTextContent('12 new transactions'), {
				timeout: 5000
			});
			await settle();
			linkTo(pathTo(account!), section('Citi'));
			expect(alertsIn(document.body)).toEqual([]);
			expect(section('Citi')).not.toHaveTextContent(NO_HISTORY_YET);
		},
		15_000
	);

	it('says why nothing came in, also when the answer broke off', async () => {
		const connection = await breakOff(504);
		failForLackOfHistory(connection);
		banks.syncByItself(connection);

		await waitFor(() => expect(section('Citi')).toHaveTextContent('Nothing was brought in.'), {
			timeout: 5000
		});
		await settle();
		expect(alertsIn(document.body).map(textOf)).toEqual([NO_HISTORY.message]);
		expect(field('Name', placeOf(picker('Plaid Checking')))).toHaveValue('Pocket money');
	}, 15_000);

	it('fails when the answer broke off and nothing runs', async () => {
		await fillIn();
		backend.failNext('POST', /\/accounts$/, undefined, 504);
		await bringIn('Citi');

		const said = () => alertsIn(section('Citi')).map(textOf).join();
		await waitFor(() => expect(said()).toMatch(/reach the app/));
		expect(field('Name', placeOf(picker('Plaid Checking')))).toHaveValue('Pocket money');
		expect(within(section('Citi')).getByRole('button', { name: 'Bring in' })).toBeEnabled();
	});

	it('says why it was refused until something else is known', async () => {
		const { connection } = await fillIn();
		banks.syncByItself(connection);
		show(true);
		await settle();
		backend.failNext('POST', /\/accounts$/, 'That name is taken.', 409);
		await bringIn('Citi');
		const said = () => alertsIn(section('Citi')).map(textOf);
		await waitFor(() => expect(said()).toEqual(['That name is taken.']));

		show(true); // looks again
		await settle();
		expect(said()).toEqual(['That name is taken.']);
	});

	it('takes nobody back who has left meanwhile', async () => {
		const { release } = await start();
		await open('/accounts');
		await settle();
		release();
		await settle();
		expect(address()).toBe('/accounts');
		await openBanks();
		linkTo(pathTo('Assets:Citi:Pocket money'), section('Citi'));
	});

	it('is nothing that SimpleFIN needs', async () => {
		addBanks();
		await openBanks();
		await addAs('Joint', 'Savings');
		const release = backend.hold('POST', /\/accounts$/);
		await bringIn(TWO_BANKS);
		await waitFor(() => expect(backend.sent).toHaveLength(1));
		await settle();
		expect(document.body).not.toHaveTextContent(NO_HISTORY_YET);
		release();
		await waitFor(() => linkTo(pathTo('Assets:Ally Bank:Joint')));
		expect(amountsIn(textOf(placeOf(linkTo(pathTo('Assets:Ally Bank:Joint')))))).toEqual(['77.05']);
		expect(screen.queryByText(NO_HISTORY_YET)).toBeNull();
	});
});

/**
 * A proxy may give up on an answer that takes minutes. Some browsers then ask again by themselves,
 * and that is refused, although the first request got through.
 */
describe('an answer that never came', () => {
	const RUNNING = "This connection is syncing right now. Wait until it's done.";
	const UNREACHABLE = /Couldn't reach the app/;
	/** The page looks every few seconds, and a few times. */
	const SOON = { timeout: 5000 };
	const LATER = { timeout: 15_000 };
	const LONG = 20_000;

	/** Every alert there was, also those that were gone again right away. */
	let alerted = new Set<string>();
	const watcher = new MutationObserver(() => {
		for (const alert of alertsIn(document.body)) alerted.add(textOf(alert));
	});
	afterEach(() => watcher.disconnect());

	const at = (name: string) => within(section(name));
	const saidAt = (name: string) => alertsIn(section(name)).map(textOf);
	const pause = (time: number) => new Promise((resolve) => setTimeout(resolve, time));
	const POST = /\/(accounts|sync)$/;
	const LOOK = /^\/api\/connections$/;

	/** The page with a bank at Plaid whose first account is filled in, next to two others. */
	async function fillIn() {
		const all = addBanks();
		const connection = addPlaid([
			banks.accountAt('Citi', 'Plaid Checking', '110.25', { kind: 'checking' }),
			banks.accountAt('Citi', 'Plaid Savings', '210.35', { kind: 'savings' })
		]);
		await openBanks();
		await type(field('Name', await decide('Plaid Checking', ADD)), 'Pocket money');
		await type(field(SINCE, bringInForm('Citi')), '2025-06-30');
		alerted = new Set();
		watcher.observe(document.body, { subtree: true, childList: true, characterData: true });
		return { ...all, connection };
	}

	function expectFilledIn(): void {
		expect(field('Name', placeOf(picker('Plaid Checking')))).toHaveValue('Pocket money');
		expect(field(SINCE, bringInForm('Citi'))).toHaveValue('2025-06-30');
		expect(at('Citi').getByRole('button', { name: 'Bring in' })).toBeEnabled();
	}

	/** What the first request does in the app: the account comes in, with 12 transactions. */
	function comesIn(connection: StoredConnection): void {
		const account = backend.addAccount({ name: 'Pocket money', bank: 'Citi', kind: 'checking' });
		connection.accounts[0]!.account = account;
		connection.next = { ...NOTHING, added: 12 };
		banks.syncByItself(connection);
	}
	const expectIn = () =>
		waitFor(() => {
			expect(section('Citi')).toHaveTextContent('12 new transactions');
			linkTo(pathTo('Assets:Citi:Pocket money'), section('Citi'));
		}, SOON);

	it(
		'is waited for when "Bring in" was refused because it is running',
		async () => {
			const { connection } = await fillIn();
			Object.assign(connection, { isSyncing: true, isWaiting: true });
			backend.failNext('POST', POST, RUNNING, 409);
			await bringIn('Citi');
			await waitFor(() => expect(section('Citi')).toHaveTextContent(NO_HISTORY_YET), SOON);
			await pause(500);
			expect(section('Citi')).toHaveTextContent(NO_HISTORY_YET);
			expect(at('Citi').getByRole('button', { name: 'Bring in' })).toBeDisabled();

			comesIn(connection);
			await expectIn();
			expect(section('Citi')).not.toHaveTextContent(NO_HISTORY_YET);
			await settle();
			expect([...alerted], 'no error, not even for a moment').toEqual([]);
			expect(backend.sent).toHaveLength(1);
		},
		LONG
	);

	it(
		'is the result when "Bring in" was refused because the account is in by now',
		{ timeout: LONG },
		async () => {
			const { connection } = await fillIn();
			comesIn(connection);
			backend.failNext('POST', POST, TAKEN, 409);
			await bringIn('Citi');

			await expectIn();
			await settle();
			expect([...alerted]).toEqual([]);
			expect(section('Citi')).not.toHaveTextContent('Nothing was brought in');
		}
	);

	it('is no excuse for a name that is taken, also after a sync that nobody has seen', async () => {
		const { connection } = await fillIn();
		connection.next = { ...NOTHING, added: 5 };
		banks.syncByItself(connection);
		backend.addAccount({ name: 'Pocket money', bank: 'Citi', kind: 'checking' });
		await bringIn('Citi');

		await waitFor(() => expect(saidAt('Citi').join()).toContain('Pocket money')); // in a second
		await settle();
		expect(saidAt('Citi')).toHaveLength(1);
		expectFilledIn();
		expect(document.body).not.toHaveTextContent('Nothing was brought in');

		await type(field('Name', placeOf(picker('Plaid Checking'))), 'Allowance');
		await bringIn('Citi');
		await waitFor(() => linkTo(pathTo('Assets:Citi:Allowance'), section('Citi')));
		await waitFor(() => expect(alertsIn(document.body)).toEqual([]));
	});

	it(
		'is what another tab started, and what was filled in here stays',
		async () => {
			const { connection } = await fillIn();
			connection.isSyncing = true;
			backend.failNext('POST', POST, RUNNING, 409);
			await bringIn('Citi');
			await pause(500);
			expect(at('Citi').getByRole('button', { name: 'Bring in' })).toBeDisabled();

			connection.next = { ...NOTHING, added: 3 };
			banks.syncByItself(connection);
			await waitFor(() => expect(section('Citi')).toHaveTextContent('3 new transactions'), SOON);
			await settle();
			expect([...alerted]).toEqual([]);
			expectFilledIn();
			await bringIn('Citi');
			await waitFor(() => linkTo(pathTo('Assets:Citi:Pocket money'), section('Citi')));
		},
		LONG
	);

	it(
		'is what another tab does when "Sync" was refused, and then its result',
		async () => {
			const { twoBanks } = await fillIn();
			twoBanks.isSyncing = true;
			backend.failNext('POST', POST, RUNNING, 409);
			await press('Sync', section(TWO_BANKS));
			await pause(500);
			expect(at(TWO_BANKS).getByRole('button', { name: 'Syncing…' })).toBeDisabled();
			expect(at(VANGUARD).getByRole('button', { name: 'Sync' })).toBeEnabled();

			twoBanks.next = { ...NOTHING, added: 7 };
			banks.syncByItself(twoBanks);
			await waitFor(() => {
				expect(section(TWO_BANKS)).toHaveTextContent('7 new transactions');
				expect(at(TWO_BANKS).getByRole('button', { name: 'Sync' })).toBeEnabled();
			}, SOON);
			await settle();
			expect([...alerted]).toEqual([]);
			expect(backend.sent).toHaveLength(1);
			expectFilledIn();
		},
		LONG
	);

	it.each([
		{ what: 'the answer broke off', status: 504, reason: undefined },
		{ what: 'it was refused', status: 409, reason: RUNNING }
	])(
		'is looked for again after two failed attempts, when $what',
		async ({ status, reason }) => {
			const { connection } = await fillIn();
			Object.assign(connection, { isSyncing: true, isWaiting: true });
			backend.failNext('POST', POST, reason, status);
			const isBack = backend.failAll('GET', LOOK, undefined, 502);
			backend.reads.length = 0;
			await bringIn('Citi');
			const looks = () => backend.reads.filter((path) => LOOK.test(path)).length;
			await waitFor(() => expect(looks()).toBeGreaterThan(1), SOON);
			await pause(500); // the page may look for more than one reason at once
			expect(alertsIn(document.body)).toEqual([]);

			isBack();
			await waitFor(() => expect(section('Citi')).toHaveTextContent(NO_HISTORY_YET), SOON);
			comesIn(connection);
			await expectIn();
			await settle();
			expect([...alerted]).toEqual([]);
		},
		LONG
	);

	it.each([{ result: 'what came in' }, { result: 'why nothing did' }])(
		'is given up after three failed attempts, but $result shows once the app is back',
		async ({ result }) => {
			const { connection } = await fillIn();
			Object.assign(connection, { isSyncing: true, isWaiting: true });
			backend.failNext('POST', POST, RUNNING, 409); // no longer the reason in the end
			await bringIn('Citi');
			await waitFor(() => expect(section('Citi')).toHaveTextContent(NO_HISTORY_YET), SOON);
			const isBack = backend.failAll('GET', LOOK, undefined, 502);
			await waitFor(() => expect(saidAt('Citi').join()).toMatch(UNREACHABLE), LATER);
			expect(alertsIn(document.body)).toHaveLength(1);
			expect(field('Name', placeOf(picker('Plaid Checking')))).toHaveValue('Pocket money');

			isBack();
			if (result === 'what came in') {
				comesIn(connection);
			} else {
				failForLackOfHistory(connection);
				banks.syncByItself(connection);
			}
			show(true); // someone looks at the page again
			if (result === 'what came in') {
				await expectIn();
			} else {
				await waitFor(() => expect(section('Citi')).toHaveTextContent(NO_HISTORY.message), SOON);
				expectFilledIn();
			}
			await settle();
			const problems = result === 'what came in' ? [] : [NO_HISTORY.message];
			expect(alertsIn(document.body).map(textOf)).toEqual(problems);
			expect(backend.sent).toHaveLength(1);
		},
		LONG
	);
});
