import { screen, waitFor, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it } from 'vitest';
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
import { NO_HISTORY, type Problem, type StoredConnection } from './testing/fake-banks';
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

describe('waiting for the history', () => {
	/** Chase at Plaid next to two other connections, with an account that is being brought in. */
	async function start() {
		const all = addBanks();
		const connection = addPlaid([
			banks.accountAt('Citi', 'Plaid Checking', '110.25', { kind: 'checking' }),
			banks.accountAt('Citi', 'Plaid Savings', '210.35', { kind: 'savings' })
		]);
		await openBanks();
		const place = await decide('Plaid Checking', ADD);
		await type(field('Name', place), 'Pocket money');
		await type(field(SINCE, bringInForm('Citi')), '2025-06-30');
		const release = backend.hold('POST', /\/accounts$/);
		await bringIn('Citi');
		await waitFor(() => expect(section('Citi')).toHaveTextContent(NO_HISTORY_YET));
		return { ...all, connection, release };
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
		failWith(connection, NO_HISTORY, 'Plaid Checking');
		connection.next!.balances = 0;
		release();

		await waitFor(() => expect(alertsAt('Plaid Checking')).toContain(NO_HISTORY.message));
		await settle();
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
