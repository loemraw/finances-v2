import { screen, waitFor, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it } from 'vitest';
import {
	backend,
	banks,
	choose,
	field,
	findAlert,
	hrefOf,
	open,
	optionsOf,
	pathTo,
	press,
	settle,
	statusText,
	textOf
} from '../accounts/testing/harness';
import { NOT_LISTED, type Problem, type StoredConnection } from './testing/fake-banks';
import {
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
	comeBack,
	CONTINUE,
	decide,
	goToPlaid,
	HERE,
	LEAVE,
	linkTo,
	openBanks,
	pathOf,
	picker,
	placeOf,
	section,
	show,
	TWO_BANKS,
	VANGUARD,
	WHICH
} from './testing/helpers';

const LOGIN = 'Log in again';
const CHOOSE = 'Choose accounts at the bank';
const NOTHING = { added: 0, moves: 0, balances: 0 };
const EXPIRED: Problem = {
	message: 'Chase wants you to log in again.',
	url: null,
	needs_login: true
};

const buttonsOf = (name: string) =>
	within(section(name))
		.getAllByRole('button')
		.map((button) => textOf(button));
const alertsAt = (name: string) => alertsIn(section(name)).map(textOf).join();
const isThere = (name: string) => screen.queryAllByRole('region', { name }).length;

/** Chase at Plaid, with a checking account that is in and a card that is left out. */
function addChase(more: Partial<StoredConnection> = {}) {
	const dollar = backend.addDollar();
	const everyday = backend.addAccount({ name: 'Everyday', bank: CHASE }, [
		[dollar, ['2026-12-01', '110.25']]
	]);
	const { checking, card } = atPlaid();
	checking.account = everyday;
	const connection = addPlaid([checking, card], { synced: '2026-12-24T20:04:00Z', ...more });
	return { connection, checking, card, everyday };
}

beforeEach(() => show(true));

describe('a connection at Plaid', () => {
	it('has the buttons that fit it, and SimpleFIN has its own', async () => {
		addBanks();
		addPlaid([banks.accountAt('Citi', 'Double Cash', '-1.00')]);
		await openBanks();
		expect(buttonsOf('Citi')).toEqual(expect.arrayContaining(['Sync', CHOOSE, 'Disconnect']));
		expect(buttonsOf('Citi')).not.toEqual(expect.arrayContaining([LOGIN]));
		expect(buttonsOf('Citi').join()).not.toContain('token');
		expect(buttonsOf(TWO_BANKS)).toContain('Use a new token');
		expect(buttonsOf(TWO_BANKS).join()).not.toMatch(/Log in|at the bank/);
	});

	it.each([
		{ what: 'the bank is silent', status: 502, reason: "Plaid didn't answer." },
		{ what: 'it was too often', status: 429, reason: 'Plaid asks to wait a minute.' },
		{
			what: "the access isn't known",
			status: 503,
			reason:
				"Plaid doesn't know this connection with the app's keys. Check them, or disconnect it."
		}
	])('says why a sync failed when $what', async ({ status, reason }) => {
		addChase();
		await openBanks();
		backend.failNext('POST', /\/sync$/, reason, status);
		await press('Sync', section(CHASE));
		await waitFor(() => expect(alertsAt(CHASE)).toContain(reason));
		expect(section(CHASE)).toHaveTextContent('Synced today, 3:04 PM');
		expect(statusText()).toBe('');
		within(section(CHASE)).getByRole('button', { name: CHOOSE });
	});

	it('says that the access is lost, which no login repairs', async () => {
		const { connection } = addChase();
		const message =
			"Plaid can't reach this bank for you any more. Disconnect it, and connect it again.";
		connection.next = { ...NOTHING, ended: { message, url: null } };
		await openBanks();
		await press('Sync', section(CHASE));
		await waitFor(() => expect(alertsAt(CHASE)).toContain(message));
		expect(buttonsOf(CHASE)).toContain('Disconnect');
		expect(buttonsOf(CHASE)).not.toContain(LOGIN);
		expect(screen.queryByRole('link', { name: 'Fix it at SimpleFIN' })).toBeNull();
	});
});

describe('logging in again', () => {
	it('is offered once a sync finds out that the bank wants it', async () => {
		const { connection } = addChase();
		connection.next = { ...NOTHING, ended: EXPIRED };
		await openBanks();
		expect(buttonsOf(CHASE)).not.toContain(LOGIN);
		await press('Sync', section(CHASE));

		await waitFor(() => expect(buttonsOf(CHASE)).toContain(LOGIN));
		expect(buttonsOf(CHASE)).not.toContain(CHOOSE);
		expect(alertsAt(CHASE)).toContain(EXPIRED.message);
		expect(statusText()).not.toMatch(/Nothing new/);
	});

	it('repairs the same connection, with everything as it was', async () => {
		const { connection, everyday } = addChase({ problem: EXPIRED });
		await openBanks();
		const link = await goToPlaid(LOGIN, section(CHASE));
		expect(link).toHaveAttribute('href', banks.links[0]!.url);
		expect(link).toHaveAttribute('target', '_blank');
		expect(backend.sent).toEqual([
			{ method: 'POST', path: '/api/connections/plaid/links', body: { connection: connection.id } }
		]);
		expect(textOf(document.body), 'it uses no other connection').not.toMatch(/10 connections/);

		banks.finishAtPlaid(connection.accounts);
		await comeBack();
		await waitFor(() => expect(statusText()).toContain('Chase works again.'));
		await waitFor(() => expect(alertsIn(document.body)).toEqual([]));
		expect(isThere(CHASE)).toBe(1);
		expect(buttonsOf(CHASE)).toContain(CHOOSE);
		expect(buttonsOf(CHASE)).not.toContain(LOGIN);
		linkTo(pathTo(everyday), section(CHASE));
		expect(choices(section(CHASE))).toEqual([LEAVE]);
		expect(screen.queryByRole('link', { name: CONTINUE })).toBeNull();
		expect(statusText()).not.toMatch(/is connected/);

		connection.next = { ...NOTHING, added: 2 };
		await press('Sync', section(CHASE));
		await waitFor(() => expect(statusText()).toContain('2 new transactions'));
	});

	it('leaves the problem there when they give up', async () => {
		addChase({ problem: EXPIRED });
		await openBanks();
		await goToPlaid(LOGIN, section(CHASE));
		banks.giveUpAtPlaid();
		await comeBack();
		await waitFor(() => expect(screen.queryByRole('link', { name: CONTINUE })).toBeNull());
		expect(alertsAt(CHASE)).toContain(EXPIRED.message);
		expect(statusText()).not.toMatch(/works again|is connected/);
		await goToPlaid(LOGIN, section(CHASE));
	});

	it('is about the connection it belongs to', async () => {
		addBanks();
		const citi = addPlaid([banks.accountAt('Citi', 'Double Cash', '-1.00')], { problem: EXPIRED });
		addPlaid([banks.accountAt('Schwab', 'Brokerage', '1.00')], { problem: EXPIRED });
		await openBanks();
		await goToPlaid(LOGIN, section('Citi'));
		expect(backend.sent[0]!.body).toEqual({ connection: citi.id });
		banks.finishAtPlaid(citi.accounts);
		await comeBack();
		await waitFor(() => expect(statusText()).toContain('Citi works again.'));
		await waitFor(() => expect(alertsAt('Citi')).toBe(''));
		expect(alertsAt('Schwab')).toContain(EXPIRED.message);
	});
});

describe('choosing accounts at the bank', () => {
	it('shows a new one among those left out, and says what is missing now', async () => {
		const { connection, checking, everyday } = addChase();
		await openBanks();
		await goToPlaid(CHOOSE, section(CHASE));
		expect(backend.sent[0]!.body).toEqual({ connection: connection.id });
		expect(section(CHASE)).toHaveTextContent('Share another account with this app, or stop');
		// The card isn't shared any more either, and is just gone.
		Object.assign(checking, { isGone: true, problem: NOT_LISTED });
		const { ira } = atPlaid();
		banks.finishAtPlaid([checking, ira]);
		await comeBack();

		await waitFor(() => expect(chosen(picker('Plaid IRA'))).toBe(LEAVE));
		await settle();
		expect(screen.queryByRole('combobox', { name: 'Plaid Card' })).toBeNull();
		expect(isThere(CHASE)).toBe(1);
		const place = placeOf(linkTo(pathTo(everyday), section(CHASE)));
		expect(alertsIn(place).map(textOf).join()).toContain(NOT_LISTED.message);
		expect(screen.queryByRole('link', { name: CONTINUE })).toBeNull();
		expect(statusText()).not.toMatch(/is connected/);
	});
});

describe('an account that got another id at the bank', () => {
	it.each(['plaid', 'simplefin'] as const)(
		'continues with the one it was: %s',
		async (provider) => {
			const { connection, checking, everyday } = addChase({ provider });
			Object.assign(checking, { isGone: true, problem: NOT_LISTED });
			const again = banks.accountAt(CHASE, 'Plaid Checking', '95.10', { kind: 'checking' });
			connection.accounts.push(again);
			const savings = backend.addAccount({ name: 'Savings', bank: 'Citi' });
			addPlaid([banks.accountAt('Citi', 'Online Savings', '5.00', { account: savings })]);
			await openBanks();
			expect(alertsAt(CHASE)).toContain(NOT_LISTED.message);

			const which = field(WHICH, await decide('Plaid Checking', HERE));
			expect(chosen(which), 'the person says so').toBe('Choose…');
			expect(optionsOf(which)).toEqual(['Choose…', 'Everyday']);
			await choose(which, 'Everyday');
			await press('Bring in', bringInForm(CHASE));

			await waitFor(() => expect(alertsIn(document.body)).toEqual([]));
			await settle();
			expect(askedFor()).toMatchObject({
				path: pathOf(connection, 'accounts'),
				accounts: [as(again, { account: everyday.id })]
			});
			const place = placeOf(linkTo(pathTo(everyday), section(CHASE)));
			expect(amountsIn(textOf(place))).toEqual(['95.10']);
			expect(backend.accounts).toHaveLength(2);
		}
	);
});

describe('"Sync all"', () => {
	const ALL = 'Sync all';

	it('is only there with more than one connection', async () => {
		addChase();
		await openBanks();
		expect(screen.queryByRole('button', { name: ALL })).toBeNull();
		addPlaid([banks.accountAt('Citi', 'Double Cash', '-1.00')]);
		await open('/accounts');
		await openBanks();
		screen.getByRole('button', { name: ALL });
	});

	it('syncs one after the other, each with its own result', async () => {
		const { twoBanks, vanguard } = addBanks();
		const citi = addPlaid([banks.accountAt('Citi', 'Double Cash', '-1.00')]);
		const [first, second, third] = [vanguard, twoBanks, citi];
		first.next = { ...NOTHING, added: 3 };
		third.next = { ...NOTHING, balances: 2 };
		await openBanks();
		const running = () => screen.queryAllByRole('button', { name: 'Syncing…' });
		const nameOf = (one: StoredConnection) => banks.nameOf(one);
		const releases = [first, second, third].map(({ id }) =>
			backend.hold('POST', new RegExp(`/${id}/sync$`))
		);
		await press(ALL);

		for (const [index, one] of [first, second, third].entries()) {
			await waitFor(() => expect(backend.sent).toHaveLength(index + 1));
			await settle();
			expect(backend.sent.map(({ path }) => path)).toEqual(
				[first, second, third].slice(0, index + 1).map((done) => pathOf(done, 'sync'))
			);
			expect(running(), nameOf(one)).toHaveLength(1);
			expect(section(nameOf(one))).toContainElement(running()[0]!);
			if (index === 1) {
				backend.failNext('POST', /\/sync$/, "SimpleFIN didn't answer.", 502);
			}
			releases[index]!();
		}
		await waitFor(() => expect(section('Citi')).toHaveTextContent('2 balances'));
		await settle();
		expect(running()).toEqual([]);
		expect(section(VANGUARD), 'the first result is still there').toHaveTextContent(
			'3 new transactions'
		);
		expect(alertsAt(TWO_BANKS)).toContain("SimpleFIN didn't answer.");
		expect(alertsIn(document.body), 'one there, and the summary').toHaveLength(2);
		expect(backend.sent).toHaveLength(3);
		// SimpleFIN's connection has two banks, and both couldn't be synced.
		expect(alertsIn(document.body)[0]).toHaveTextContent(
			`2 of 4 banks synced. 3 new transactions. ${TWO_BANKS} couldn't be synced.`
		);
		const link = (name: string) => screen.getAllByRole('link', { name })[0]!;
		expect(hrefOf(link('3 new transactions'))).toBe('/transactions?q=status%3A%21');
		expect(link(`${TWO_BANKS} couldn't be synced.`)).toHaveAttribute('href', `#${second.id}`);
		expect(section(TWO_BANKS)).toHaveAttribute('id', second.id);
		expect(screen.getByRole('button', { name: ALL })).toBeEnabled();
	});

	it.each([
		{ what: 'found something', added: 4, said: '3 banks synced. 4 new transactions.' },
		{ what: 'found nothing', added: 0, said: '3 banks synced. No new transactions.' }
	])('sums it up when it $what', async ({ added, said }) => {
		const { twoBanks } = addBanks();
		twoBanks.next = { ...NOTHING, added };
		await openBanks();
		await press(ALL);
		await waitFor(() => expect(statusText()).toContain(said));
		expect(section(TWO_BANKS)).not.toHaveTextContent(said);

		await press('Sync', section(VANGUARD));
		await settle();
		expect(statusText()).not.toContain(said);
	});

	it('names each bank that needs someone, also one of several in a connection', async () => {
		const { twoBanks } = addBanks();
		addChase().connection.next = { ...NOTHING, ended: EXPIRED };
		twoBanks.next = {
			...NOTHING,
			change: ({ accounts }) => {
				accounts.find(({ bank }) => bank === 'Ally Bank')!.problem = EXPIRED;
			}
		};
		await openBanks();
		await press(ALL);
		await waitFor(() =>
			expect(alertsIn(document.body).map(textOf)).toContain(
				'2 of 4 banks synced. Ally Bank needs you to log in again. Chase needs you to log in again.'
			)
		);
	});

	it('keeps what was chosen for accounts that are left out', async () => {
		addBanks();
		await openBanks();
		await decide('Joint', HERE);
		await press(ALL);
		await waitFor(() => expect(backend.saved).toHaveLength(2));
		await settle();
		expect(chosen(picker('Joint'))).toBe(HERE);
	});
});

describe('disconnecting a bank at Plaid', () => {
	/** Asks to disconnect, and answers yes. */
	async function disconnect(name: string): Promise<void> {
		await press('Disconnect', section(name));
		let question = await screen.findByRole('button', { name: 'Keep it' });
		while (!within(question).queryByRole('button', { name: 'Disconnect' })) {
			question = question.parentElement!;
		}
		await press('Disconnect', question);
	}

	it('says before that the connection stays used up, which SimpleFIN has not', async () => {
		addBanks();
		addPlaid([banks.accountAt('Citi', 'Double Cash', '-1.00')]);
		await openBanks();
		await press('Disconnect', section(TWO_BANKS));
		await settle();
		expect(section(TWO_BANKS)).not.toHaveTextContent(/used up/i);
		await press('Keep it');
		await press('Disconnect', section('Citi'));
		await waitFor(() => expect(section('Citi')).toHaveTextContent(/used up/i));
		expect(textOf(section('Citi'))).toMatch(/accounts and transactions[^.]* stay/i);
		expect(backend.sent).toEqual([]);
	});

	it.each([null, 'Plaid may still count this connection, because it has other keys.'])(
		'takes it away, and says what there is left to say: %s',
		async (note) => {
			const { everyday } = addChase();
			banks.note = note;
			await openBanks();
			await disconnect(CHASE);

			await waitFor(() => expect(isThere(CHASE)).toBe(0));
			await settle();
			if (note) expect(document.body).toHaveTextContent(note);
			else expect(document.body).not.toHaveTextContent(/may still|null|undefined/i);
			expect(backend.accounts).toContain(everyday);
			expect(alertsIn(document.body).filter((one) => !note || !textOf(one).includes(note))).toEqual(
				[]
			);
		}
	);

	it('keeps it when Plaid cannot be reached', async () => {
		addChase();
		await openBanks();
		const reason = "Plaid didn't answer, so the connection is still there.";
		backend.failNext('DELETE', /connections/, reason, 502);
		await disconnect(CHASE);
		await findAlert(reason);
		expect(isThere(CHASE)).toBe(1);
	});
});
