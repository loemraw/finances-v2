import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';
import {
	backend,
	banks,
	field,
	hrefOf,
	open,
	press,
	settle,
	statusText,
	textOf,
	transactions
} from '../accounts/testing/harness';
import { addBooks, openList, row } from '../transactions/testing/helpers';
import { AGAIN, reasonOf } from './testing/fake-banks';
import { addBanks, alertsIn, openBanks, section, TWO_BANKS, VANGUARD } from './testing/helpers';

const NOTHING = { added: 0, moves: 0, balances: 0 };
const EVENING = '2026-12-24T23:30:00Z'; // 6:30 pm in New York
const TOMORROW = '2026-12-25T11:30:00Z'; // 6:30 am

const alertTexts = () => alertsIn(document.body).map(textOf);

const button = (name: string, connection = TWO_BANKS) =>
	within(section(connection)).getByRole('button', { name });

/** Someone comes back to the page after a while, which looks for news then. */
async function comeBack(minutes: number): Promise<void> {
	vi.setSystemTime(Date.now() + minutes * 60_000);
	await fireEvent(document, new Event('visibilitychange'));
	await settle();
}

describe('syncs by themselves', () => {
	it('are announced, in the time zone of whoever looks', async () => {
		addBanks().twoBanks.synced = EVENING;
		banks.nextSync = TOMORROW;
		await openBanks();

		expect(section(TWO_BANKS)).toHaveTextContent('Synced today, 6:30 PM. Next at 6:30 AM.');
		expect(section(VANGUARD)).toHaveTextContent('Not synced yet. Next at 6:30 AM.');
	});

	it('are shown while one is running, with what it did once it is done', async () => {
		const { twoBanks } = addBanks();
		twoBanks.isSyncing = true;
		await openBanks();
		expect(button('Syncing…')).toBeDisabled();
		expect(button('Disconnect')).toBeDisabled();
		expect(button('Sync', VANGUARD)).toBeEnabled();

		banks.next = { added: 4, moves: 1, balances: 0 };
		vi.setSystemTime(Date.now() + 60_000);
		banks.syncByItself(twoBanks);
		// Without doing anything, a few seconds later.
		await waitFor(() => expect(statusText()).toContain('4 new transactions, 1 move'), {
			timeout: 5000
		});

		expect(button('Sync')).toBeEnabled();
		expect(section(TWO_BANKS)).toHaveTextContent('Synced today, 9:31 PM');
		expect(textOf(section(VANGUARD))).not.toMatch(/new transaction/);
		const link = within(section(TWO_BANKS)).getByRole('link', { name: '4 new transactions' });
		expect(hrefOf(link)).toBe('/transactions?q=status%3A%21');
		expect(backend.sent).toEqual([]);
	});

	it('are noticed on a page that was open before', async () => {
		const { twoBanks } = addBanks();
		await openBanks();
		twoBanks.isSyncing = true;
		await comeBack(1);
		expect(button('Syncing…')).toBeDisabled();

		banks.next = { ...NOTHING, ended: { message: 'SimpleFIN is on holiday.', url: null } };
		banks.syncByItself(twoBanks);
		await comeBack(1);

		expect(alertTexts()).toEqual(['SimpleFIN is on holiday.']);
		expect(statusText()).toBe('');
		expect(button('Sync')).toBeEnabled();
	});

	it('are no failure when someone presses "Sync" meanwhile', async () => {
		const { twoBanks } = addBanks();
		await openBanks();
		banks.obstacle = 'another sync is running';
		twoBanks.isSyncing = true;
		await press('Sync', section(TWO_BANKS));
		await settle();

		expect(alertTexts()).toEqual([]);
		expect(button('Syncing…')).toBeDisabled();
	});

	it('say what they did when they are done before someone presses "Sync"', async () => {
		const { twoBanks } = addBanks();
		await openBanks();
		banks.next = { added: 2, moves: 0, balances: 0 };
		banks.syncByItself(twoBanks);
		banks.obstacle = 'another sync is running';
		await press('Sync', section(TWO_BANKS));

		await waitFor(() => expect(statusText()).toBe('2 new transactions'));
		expect(alertTexts()).toEqual([]);
	});
});

describe('a sync', () => {
	it.each([
		[NOTHING, "Nothing new. 1 account couldn't be updated."],
		[{ added: 1, moves: 0, balances: 0 }, "1 new transaction. 1 account couldn't be updated."]
	])('says how many accounts it left out, after %o', async (found, said) => {
		addBanks();
		await openBanks();
		banks.next = {
			...found,
			change: ({ accounts }) => (accounts[0]!.problem = { message: 'Chase is silent.', url: null })
		};
		await press('Sync', section(TWO_BANKS));

		await waitFor(() => expect(statusText()).toBe(said));
	});

	it('says once why it failed, and that stays after coming back', async () => {
		addBanks();
		await openBanks();
		banks.obstacle = 'SimpleFIN is silent';
		await press('Sync', section(TWO_BANKS));
		await waitFor(() => expect(button('Sync')).toBeEnabled());
		expect(alertTexts()).toEqual([reasonOf('SimpleFIN is silent')]);

		await openBanks();
		expect(alertTexts()).toEqual([reasonOf('SimpleFIN is silent')]);
	});

	it.each([
		{ what: 'and shows what it did', runs: true },
		{ what: 'unless nothing runs', runs: false }
	])(
		'has not failed when a proxy gives up on the answer, $what',
		async ({ runs }) => {
			const { twoBanks } = addBanks();
			await openBanks();
			backend.failNext('POST', /\/sync$/, undefined, 504);
			twoBanks.isSyncing = runs;
			await press('Sync', section(TWO_BANKS));
			await settle();
			if (runs) {
				expect(alertTexts()).toEqual([]);
				expect(button('Syncing…')).toBeDisabled();
				banks.next = { added: 5, moves: 0, balances: 0 };
				banks.syncByItself(twoBanks);
				await waitFor(() => expect(statusText()).toBe('5 new transactions'), { timeout: 5000 });
			}
			expect(alertTexts().join()).toMatch(runs ? /^$/ : /reach the app/);
			await waitFor(() => expect(button('Sync')).toBeEnabled());
		},
		10_000
	);

	it('says when it works again, in the time zone of whoever looks', async () => {
		addBanks();
		await openBanks();
		banks.obstacle = 'there were too many';
		await press('Sync', section(TWO_BANKS));

		expect(AGAIN).toContain('22:11:20Z');
		const said = `${reasonOf('there were too many')} It works again tomorrow, 5:12 PM.`;
		await waitFor(() => expect(alertTexts()).toEqual([said]));
	});

	it('is not the main button when only a new token helps', async () => {
		const { twoBanks } = addBanks();
		twoBanks.problem = { message: 'The access has ended.', url: null, needs_token: true };
		await openBanks();

		const isMain = (one: HTMLElement) => one.dataset.variant === 'primary';
		expect(isMain(button('Use a new token'))).toBe(true);
		expect(isMain(button('Sync'))).toBe(false);
		expect(isMain(button('Use a new token', VANGUARD))).toBe(false);
		expect(isMain(screen.getByRole('button', { name: 'Sync all' }))).toBe(true);

		banks.connections = banks.connections.filter((one) => one !== twoBanks);
		await openBanks();
		expect(isMain(button('Sync', VANGUARD))).toBe(true);
	});
});

describe('an alert', () => {
	const LOGIN = 'River Bank needs you to log in again.';
	const alert = (text: string) => ({ kind: 'login' as const, text, connection: 'x' });
	const PAGES = [
		'/accounts',
		'/transactions',
		'/budgets',
		'/history',
		'/settings',
		'/accounts/new'
	];

	it.each(PAGES)('is on %s and leads to Banks', async (path) => {
		addBanks();
		banks.alerts = [alert(LOGIN)];
		const release = backend.hold('GET', /\/alerts$/);
		const opening = open(path, true);
		await settle();
		expect(document.querySelector('h1')).toBeNull(); // so nothing on the page moves later
		release();
		await opening;

		expect(hrefOf(await screen.findByRole('link', { name: LOGIN }))).toBe('/banks');
	});

	it('is one line if there are several, and goes away with the next page', async () => {
		addBanks();
		banks.alerts = [alert(LOGIN), alert("Hill Bank hasn't synced for 3 days.")];
		await open('/history', true);
		expect(screen.getByRole('link', { name: '2 problems with your banks' })).toBeInTheDocument();

		await open('/banks', true); // which says it at each bank
		expect(screen.queryByRole('link', { name: /problems with/ })).toBeNull();

		banks.alerts = [];
		await open('/history', true);
		expect(alertsIn(document.body)).toEqual([]);
	});

	it('keeps no page from opening when it is not known', async () => {
		addBanks();
		backend.failNext('GET', /\/alerts$/, 'The disk is slow');
		await open('/accounts', true);

		expect(screen.getByRole('heading', { level: 1, name: 'Accounts' })).toBeInTheDocument();
		expect(alertsIn(document.body)).toEqual([]);
	});
});

describe('"Add transaction"', () => {
	it('says so if a bank brings in what happens in the account', async () => {
		addBanks();
		await open('/transactions/new');
		const account = field('Account');
		const choose = async (select: HTMLElement, name: RegExp) => {
			const option = within(select).getByRole<HTMLOptionElement>('option', { name });
			await fireEvent.change(select, { target: { value: option.value } });
		};

		await choose(account, /^Everyday/);
		expect(account).toHaveAccessibleDescription(
			"Chase brings in this account's transactions by itself."
		);
		await choose(account, /^Visa/);
		expect(account).not.toHaveAccessibleDescription();
		await choose(field('Category or account'), /^Rainy day/);
		expect(field('Category or account')).toHaveAccessibleDescription(
			"Ally Bank brings in this account's transactions by itself."
		);
	});
});

it('shows a transaction of nothing as $0.00', async () => {
	addBooks();
	transactions.add('2026-12-23 ! Card check\n    Assets:Visa    0.00 USD\n    Expenses:Fees');
	await openList();
	expect(textOf(row('Card check, Dec 23'))).toContain('$0.00');
});
