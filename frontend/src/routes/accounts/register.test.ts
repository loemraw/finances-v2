import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	CHANGED,
	choose,
	countAmount,
	expectAmount,
	expectOthers,
	field,
	findAlert,
	findField,
	noField,
	offersOlder,
	open,
	optionsOf,
	pathTo,
	press,
	rowOf,
	settle,
	showOlderFromKeyboard,
	statusText,
	textOf,
	textOutsideTables,
	type
} from './testing/harness';
import type { Entry, StoredAccount } from './testing/fake-backend';

/** What happened in an account: the table "History" on its page. */

const NOV_15 = '2026-11-15';
const DEC_15 = '2026-12-15';

const holdingsTable = () => screen.findByRole('table', { name: 'Holdings' });
const historyTable = () => screen.findByRole('table', { name: 'History' });

/** The rows about these entries, from top to bottom, by their descriptions. */
const described = (table: HTMLElement, descriptions: string[]) =>
	within(table)
		.getAllByRole('row')
		.flatMap((row) => descriptions.filter((words) => textOf(row).includes(words)));

/** An account with updates and ordinary transactions of two assets. */
function addBrokerage(): StoredAccount {
	const dollar = backend.addDollar();
	const etf = backend.addAsset('VTI', 'Total Market ETF');
	const account = backend.addAccount({ name: 'Brokerage' }, [
		[dollar, ['2026-10-01', '900.25', 'Opening balance']],
		[etf, ['2026-10-01', '40.5', 'First buy']]
	]);
	backend.addTransaction(account, dollar, [NOV_15, '-120.75', 'Moving van']);
	backend.addTransaction(account, dollar, ['2025-12-31', '15.5', 'Old year']);
	backend.addTransaction(account, etf, [DEC_15, '1.75', 'Second buy']);
	return account;
}

describe('what happened in an account', () => {
	it('lists the date, description, change and balance of each entry, newest first', async () => {
		const account = addBrokerage();
		await open(pathTo(account));

		const picker = await findField('Holding');
		await choose(
			picker,
			optionsOf(picker).find((option) => /USD|US Dollar/.test(option))!
		);
		await waitFor(async () => expect(await historyTable()).toHaveTextContent('Moving van'));

		const table = await historyTable();
		const all = ['Moving van', 'Opening balance', 'Old year', 'First buy', 'Second buy'];
		expect(described(table, all)).toEqual(['Moving van', 'Opening balance', 'Old year']);

		for (const [name, date, change, balance] of [
			['Moving van', 'Nov 15', '120.75', '779.5'],
			['Opening balance', 'Oct 1', '884.75', '900.25'],
			['Old year', 'Dec 31, 2025', '15.5', '15.5']
		] as const) {
			const words = textOf(rowOf(table, name));
			expect(words).toContain(date);
			// Dollars may be shown as money or as the quantity they are.
			for (const amount of [change, balance]) {
				expect(words).toMatch(new RegExp(`(?<![\\d.,])${amount.replace('.', '\\.')}`));
			}
		}
		expect(textOf(rowOf(table, 'Moving van'))).toMatch(/−\$?120\.75/);
	});

	it('shows changes and balances with every digit', async () => {
		backend.addDollar();
		const coin = backend.addAsset('BTC', 'Bitcoin');
		const account = backend.addAccount({ name: 'Wallet' }, [[coin, [NOV_15, '1.5', 'Found']]]);
		backend.addTransaction(account, coin, [DEC_15, '-0.123456789012345678', 'Lunch']);
		await open(pathTo(account));

		const words = textOf(rowOf(await historyTable(), 'Lunch'));
		expectAmount(words, '−0.123456789012345678');
		expectAmount(words, '1.376543210987654322');
	});

	it.each<{ symbol: string; entries: string[]; rows: [string, string][] }>([
		{
			symbol: 'USD',
			entries: ['13.8', '3766.2', '-1.005'],
			rows: [
				['13.80', '13.80'],
				['3,766.20', '3,780.00'],
				['−1.005', '3,778.995'] // every digit, never rounded
			]
		},
		{
			symbol: 'JPY',
			entries: ['500', '1500', '-0.5'],
			rows: [
				['500', '500'],
				['1,500', '2,000'],
				['−0.5', '1,999.5']
			]
		},
		{
			symbol: 'VTI', // three letters, but not a currency
			entries: ['0.5', '309.5', '-1.25'],
			rows: [
				['0.5', '0.5'],
				['309.5', '310'],
				['−1.25', '308.75']
			]
		}
	])('shows the usual decimals of a currency, and others as recorded: $symbol', async (example) => {
		const { symbol, entries, rows } = example;
		const dollar = backend.addDollar();
		const asset = symbol === 'USD' ? dollar : backend.addAsset(symbol);
		const account = backend.addAccount({ name: 'Everyday' }, [
			[asset, ['2026-10-01', entries[0]!, 'First.']]
		]);
		backend.addTransaction(account, asset, [NOV_15, entries[1]!, 'Second.']);
		backend.addTransaction(account, asset, [DEC_15, entries[2]!, 'Third.']);
		await open(pathTo(account));

		const table = await historyTable();
		for (const [index, name] of ['First.', 'Second.', 'Third.'].entries()) {
			const words = textOf(rowOf(table, name)).replaceAll('$', '');
			const [change, balance] = rows[index]!;
			expectAmount(words, change);
			expectAmount(words, balance);
			if (change === balance) expect(countAmount(words, change)).toBeGreaterThan(1);
		}
	});

	it('has the change of each entry before its balance, which has a name', async () => {
		const account = addBrokerage();
		await open(pathTo(account, '?holding=VTI'));

		await waitFor(async () => expect(await historyTable()).toHaveTextContent('Second buy'));
		const table = await historyTable();
		const words = textOf(rowOf(table, 'Second buy'));
		expect(words.indexOf('1.75')).toBeGreaterThan(-1);
		expect(words.indexOf('42.25')).toBeGreaterThan(words.indexOf('1.75'));
		// In each row on a phone, and above the column on a desktop.
		expect(textOf(table)).toMatch(/\bBalance\b/);
	});

	it('shows what was just recorded, for the holding it was recorded for', async () => {
		const account = addBrokerage();
		await open(pathTo(account));

		await press('Update VTI');
		const form = await screen.findByRole('form', { name: 'Update VTI' });
		await type(field('Quantity', form), '45');
		await type(field('Note (optional)', form), 'Statement');
		await press('Save', form);

		await waitFor(async () => {
			const all = ['Statement', 'Second buy', 'First buy', 'Moving van'];
			expect(described(await historyTable(), all)).toEqual([
				'Statement',
				'Second buy',
				'First buy'
			]);
		});
		const words = textOf(rowOf(await historyTable(), 'Statement'));
		expect(words).toContain('Dec 24');
		expectAmount(words, '2.75');
		expectAmount(words, '45');
		expect(field('Holding')).toHaveDisplayValue(/VTI|Total Market ETF/);
	});

	it('follows the holding whose update form was opened', async () => {
		const account = addBrokerage();
		await open(pathTo(account));
		await findField('Holding');

		// Both ways, so that neither can be where the page happens to start.
		for (const [name, option, entry] of [
			['VTI', /VTI|Total Market ETF/, 'Second buy'],
			['USD', /USD|US Dollar/, 'Moving van'],
			['VTI', /VTI|Total Market ETF/, 'Second buy']
		] as const) {
			await press(`Update ${name}`);
			await screen.findByRole('form', { name: `Update ${name}` });
			await waitFor(() => expect(field('Holding')).toHaveDisplayValue(option));
			await waitFor(async () => expect(await historyTable()).toHaveTextContent(entry));
		}
	});

	it('has no picker when there is only one holding', async () => {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Everyday' }, [[dollar, [DEC_15, '10', 'Found']]]);
		await open(pathTo(account));

		expect(await historyTable()).toHaveTextContent('Found');
		expect(noField('Holding')).toBe(true);
	});

	/** An account with this many entries, a day apart, called "Entry 1" to the newest. */
	async function openMany(count: number): Promise<StoredAccount> {
		backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		const entries = Array.from({ length: count }, (_, index): Entry => {
			const date = new Date(Date.UTC(2026, 11, 24 - (count - 1 - index), 12));
			return [date.toISOString().slice(0, 10), String(5001 + index), `Entry ${index + 1}.`];
		});
		const account = backend.addAccount({ name: 'Brokerage' }, [[etf, ...entries]]);
		await open(pathTo(account));
		await historyTable();
		return account;
	}

	const entriesShown = async () =>
		(textOf(await historyTable()).match(/Entry \d+\./g) ?? []).map((name) =>
			parseInt(name.slice(6))
		);

	it('shows 100 at a time, and the older ones when asked', async () => {
		await openMany(205);
		const first = await entriesShown();
		expect(first).toHaveLength(100);
		expect([first[0], first.at(-1)]).toEqual([205, 106]);
		// The oldest one shown is a change from an entry that isn't.
		expectAmount(textOf(rowOf(await historyTable(), 'Entry 106.')), '1');

		await press('Show older');
		await waitFor(async () => expect(await entriesShown()).toContain(6));
		const second = await entriesShown();
		expect(second).toEqual(Array.from({ length: second.length }, (_, i) => second[0]! - i));
		expect(second).toContain(105);
		expect(second).not.toContain(5);

		await press('Show older');
		await waitFor(async () => expect((await entriesShown()).at(-1)).toBe(1));
		expect(offersOlder(), 'nothing is older').toBe(false);
	});

	it('moves the focus to the first older entry once there is nothing older to ask for', async () => {
		await openMany(103);

		await showOlderFromKeyboard();

		await waitFor(() => expect(offersOlder()).toBe(false));
		await waitFor(async () => {
			const row = rowOf(await historyTable(), 'Entry 3.');
			expect(row).toContainElement(document.activeElement as HTMLElement);
		});
	});

	it('offers nothing older when there is nothing', async () => {
		await openMany(100);

		expect(await entriesShown()).toHaveLength(100);
		expect(offersOlder()).toBe(false);
	});

	it('keeps what is shown when the older ones fail to load', async () => {
		await openMany(101);
		backend.failNext('GET', /register\?.*before=/, 'The database is locked');

		await press('Show older');
		await findAlert('The database is locked');
		expect(await entriesShown()).toHaveLength(100);

		await press('Show older');
		await waitFor(async () => expect(await entriesShown()).toContain(1));
	});
});

describe('deleting an entry', () => {
	it('is only possible for one made by "Update"', async () => {
		addBrokerage();
		await open(pathTo('Assets:Brokerage', '?holding=VTI'));

		await waitFor(async () => expect(await historyTable()).toHaveTextContent('Second buy'));
		const table = await historyTable();
		const deletes = within(table).getAllByRole('button', { name: /delete/i });
		expect(deletes).toEqual([
			within(rowOf(table, 'First buy')).getByRole('button', {
				name: 'Delete entry for Oct 1, 2026'
			})
		]);
	});

	it.each<{ which: string; entries: Entry[]; backTo: string }>([
		{
			which: 'the current entry',
			entries: [
				[NOV_15, '40.5'],
				[DEC_15, '42.1']
			],
			backTo: '40.5'
		},
		{ which: 'the only entry', entries: [[DEC_15, '42.1']], backTo: '0' }
	])('asks before deleting $which and says what is left', async ({ entries, backTo }) => {
		backend.addDollar();
		const etf = backend.addAsset('VTI', 'Total Market ETF');
		const account = backend.addAccount({ name: 'Brokerage' }, [[etf, ...entries]]);
		const { id } = account.entries.at(-1)!;
		const expected = backend.textOf(id);
		await open(pathTo(account));
		const ask = 'Delete entry for Dec 15, 2026';
		await screen.findByRole('button', { name: ask });
		const mentions = () => countAmount(textOf(document.body), backTo);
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
		expect(backend.sent).toEqual([
			{ method: 'DELETE', path: `/api/entries/${id}`, body: { expected } }
		]);
		if (backTo === '0') {
			await waitFor(() => expect(document.body).toHaveTextContent('Nothing in this account yet.'));
		} else {
			await waitFor(async () => {
				expectAmount(textOf(rowOf(await holdingsTable(), 'VTI')), backTo);
			});
		}
		expect(screen.queryByRole('alert')).toBeNull();
	});

	/** An account with an entry in October, November and December. */
	async function openThree() {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Everyday' }, [
			[dollar, ['2026-10-15', '38.25'], [NOV_15, '40.5'], [DEC_15, '42.1']]
		]);
		await open(pathTo(account));
		await screen.findByRole('button', { name: 'Delete entry for Nov 15, 2026' });
		return { account, dollar };
	}

	it('names the quantity of the entry it asks about', async () => {
		await openThree();
		const before = countAmount(textOf(document.body).replaceAll('$', ''), '40.50');

		await press('Delete entry for Nov 15, 2026');
		await screen.findByRole('button', { name: 'Keep entry' });

		expect(countAmount(textOf(document.body).replaceAll('$', ''), '40.50')).toBeGreaterThan(before);
	});

	it('does not say the quantity changes when an older entry is deleted', async () => {
		const { account, dollar } = await openThree();
		const before = countAmount(textOf(document.body), '38.25');

		await press('Delete entry for Nov 15, 2026');
		await screen.findByRole('button', { name: 'Keep entry' });
		expect(countAmount(textOf(document.body), '38.25')).toBe(before);
		// "goes back to 40.5" would be the entry being deleted.
		expect(textOf(document.body)).not.toMatch(/\bto \$?(38\.25|40\.50?|0(\.00)?)(?!\d|[.,]\d)/);

		await press('Delete entry');
		await waitFor(() => expect(account.entries).toHaveLength(2));
		expect(backend.quantityOf(account, dollar)).toBe('42.1');
	});

	it.each([
		{ late: 'the account', path: /\/api\/account\?/ },
		{ late: 'its history', path: /register/ }
	])('never mixes old and new when $late comes late', async ({ path }) => {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Everyday' }, [
			[dollar, [NOV_15, '40.5', 'First'], [DEC_15, '42.1', 'Second']]
		]);
		await open(pathTo(account));
		await press('Delete entry for Dec 15, 2026');
		await screen.findByRole('button', { name: 'Delete entry' });
		await settle();

		/** Which parts of the page are old, leaving out a table that isn't there. */
		const old = () => {
			const [entries, holdings] = ['History', 'Holdings'].map((name) =>
				screen.queryByRole('table', { name })
			);
			return {
				...(entries && { entries: textOf(entries).includes('Second') }),
				...(holdings && { quantity: textOf(holdings).includes('42.1') }),
				value: textOutsideTables().includes('$42.10')
			};
		};
		expect(old()).toEqual({ entries: true, quantity: true, value: true });
		const seen: ReturnType<typeof old>[] = [];
		const watcher = new MutationObserver(() => seen.push(old()));
		watcher.observe(document.body, { childList: true, characterData: true, subtree: true });
		const release = backend.hold('GET', path);

		await press('Delete entry');
		await settle();
		release();

		await waitFor(() => expect(old()).toEqual({ entries: false, quantity: false, value: false }));
		watcher.disconnect();
		const mixed = seen.filter((state) => new Set(Object.values(state)).size > 1);
		expect(mixed, 'moments with old and new together').toEqual([]);
		expect(textOutsideTables()).toContain('$40.50');
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('says which entry was deleted', async () => {
		await openThree();
		await press('Delete entry for Nov 15, 2026');
		expect(statusText()).not.toContain('Deleted');

		await press('Delete entry');

		await waitFor(() => expect(statusText()).toContain('Deleted the entry for Nov 15, 2026.'));
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('is refused when the entry was changed since it was opened', async () => {
		const { account } = await openThree();
		await press('Delete entry for Dec 15, 2026');
		await screen.findByRole('button', { name: 'Delete entry' });
		await settle();
		account.entries.at(-1)!.amount = '4210';

		await press('Delete entry');

		await findAlert(CHANGED);
		expect(account.entries).toHaveLength(3);
		expect(statusText()).not.toMatch(/deleted|saved/i);
	});

	it('gives the reason when the entry cannot be read, and deletes nothing', async () => {
		const { account } = await openThree();
		const stop = backend.failAll('GET', /entries/, 'The database is locked');

		await press('Delete entry for Dec 15, 2026');
		await settle();
		const confirm = screen.queryByRole('button', { name: 'Delete entry' });
		if (confirm && !confirm.hasAttribute('disabled')) await press('Delete entry');

		await findAlert('The database is locked');
		expect(account.entries).toHaveLength(3);
		stop();
	});

	it('allows nothing else while an entry is being deleted', async () => {
		const { account } = await openThree();
		await press('Delete entry for Dec 15, 2026');
		const confirm = await screen.findByRole('button', { name: 'Delete entry' });
		const release = backend.hold('DELETE', /entries/);
		backend.failNext('DELETE', /entries/, 'The database is locked');
		const others = ['Add holding', 'Update USD', 'Delete entry for Nov 15, 2026'];

		await press('Delete entry');
		await settle();
		await expectOthers('disabled', confirm, ['Keep entry', ...others]);

		release();
		await findAlert('The database is locked');
		await expectOthers('enabled', confirm, others);
		expect(account.entries).toHaveLength(3);
	});
});
