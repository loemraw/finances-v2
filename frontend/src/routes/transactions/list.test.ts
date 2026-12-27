import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	choose,
	field,
	findAlert,
	findAlertAsWritten,
	follow,
	goBack,
	offersOlder,
	open,
	pick,
	press,
	settle,
	textOf,
	transactions,
	type
} from '../accounts/testing/harness';
import { BAD_DATE, BAD_EXPRESSION } from './testing/fake-transactions';
import {
	addAccounts,
	addBooks,
	expectMoney,
	HARDWARE,
	listed,
	MARKET,
	openList,
	picker,
	RENT,
	row,
	search,
	searchBox,
	searched,
	startSearch,
	WHOLE_FOODS,
	words,
	wordsAt
} from './testing/helpers';

const noPicker = (who: string) => within(row(who)).queryByRole('combobox') === null;

describe('the list', () => {
	it('shows each kind of transaction, newest first', async () => {
		addAccounts();
		backend.addAsset('VTI', 'Total Market ETF');
		backend.addAccount({ name: 'Brokerage', bank: 'Vanguard', kind: 'investments' });
		for (const entry of [
			'2025-12-31 Opening\n    Assets:Ally Bank:Checking  9,100.00 USD\n    Equity:Opening balances',
			'2026-12-01 ! Whole Foods\n    Expenses:Food:Groceries  84.20 USD\n    Assets:Ally Bank:Checking',
			'2026-12-02 * Return desk\n    Assets:Ally Bank:Checking  12.50 USD\n    Expenses:Food:Groceries',
			[
				'2026-12-05 * Big Store',
				'    Expenses:Food:Groceries  40.00 USD',
				'    Expenses:Household  44.25 USD',
				'    Expenses:Clothes  6.25 USD',
				'    Assets:Ally Bank:Checking'
			].join('\n'),
			[
				'2026-12-10 * Buy the market',
				'    Assets:Vanguard:Brokerage  0.8191 VTI @@ 300.00 USD',
				'    Assets:Ally Bank:Checking  -300.00 USD'
			].join('\n'),
			'2026-12-15 * To the side\n    Assets:Ally Bank:Checking  -500.00 USD\n    Assets:Ally Bank:Savings',
			'2026-12-20 * Acme\n    Assets:Ally Bank:Checking  2,400.00 USD\n    Income:Salary',
			'2026-12-28 * Rent\n    Expenses:Rent  1,500.00 USD\n    Assets:Ally Bank:Checking'
		]) {
			transactions.add(entry);
		}
		await openList();

		expect(screen.getByRole('heading', { level: 1, name: 'Transactions' })).toBeVisible();
		const names = [
			'Rent, Dec 28',
			'Acme, Dec 20',
			'To the side, Dec 15',
			'Buy the market, Dec 10',
			'Big Store, Dec 5',
			'Return desk, Dec 2',
			'Whole Foods, Dec 1',
			'Opening, Dec 31, 2025'
		];
		expect(listed()).toEqual(names);
		for (const name of names) {
			const [, payee, date] = /^(.*?), (.*)$/.exec(name)!;
			expect(words(name)).toContain(payee);
			expect(words(name)).toContain(date);
		}
		const [rent, acme, move, trade, split, refund, food, opening] = names as [
			...[string, string, string, string, string, string, string, string]
		];

		for (const [who, amount, category] of [
			[rent, '−1,500.00', 'Rent'],
			[acme, '2,400.00', 'Salary'],
			[refund, '12.50', 'Food: Groceries'],
			[food, '−84.20', 'Food: Groceries']
		] as const) {
			expectMoney(words(who), amount);
			expect(picker(who)).toHaveDisplayValue(category);
			expect(words(who)).toContain('Checking');
		}
		expect(textOf(document.body), 'accounts go without root and bank').not.toMatch(/Assets|Ally/);

		expect(words(move)).toContain('Checking → Savings');
		expectMoney(words(move), '500.00');
		expect(words(trade)).toMatch(/\$?300(\.00)?( USD)? → 0\.8191 VTI/);
		expect(words(trade)).not.toMatch(/[−-]\$?300/);
		expect(row(split)).toHaveAccessibleName(/Split\W+3\b/);
		expect(wordsAt(split)).not.toContain('90.50');
		expectMoney(words(opening), '9,100.00');
		for (const who of [move, trade, split]) expect(noPicker(who), who).toBe(true);

		const saying = (mark: string) => names.filter((name) => words(name).includes(mark));
		expect(saying('Upcoming')).toEqual([rent]);
		expect(saying('To review')).toEqual([food]);

		await press(`Details of ${split}`);
		await waitFor(() => expect(wordsAt(split)).toContain('−$90.50'));
	});

	it('tells two accounts of the same name apart', async () => {
		addAccounts();
		backend.addAccount({ name: 'Checking', bank: 'Chase' });
		transactions.add(
			'2026-12-01 * Whole Foods\n    Expenses:Household  84.20 USD\n    Assets:Chase:Checking'
		);
		transactions.add(
			'2026-12-10 * Corner Hardware\n    Expenses:Household  19.90 USD\n    Assets:Ally Bank:Checking'
		);
		transactions.add(
			'2026-12-20 * To the side\n    Assets:Ally Bank:Checking  -500.00 USD\n    Assets:Chase:Checking'
		);
		await openList();

		expect(words(WHOLE_FOODS)).toMatch(/Chase.*Checking|Checking.*Chase/);
		expect(words(HARDWARE)).toMatch(/Ally Bank.*Checking|Checking.*Ally Bank/);
		expect(words('To the side, Dec 20')).toMatch(/Ally Bank.* → .*Chase/);
	});

	it('says when there is nothing yet, which is not the same as nothing found', async () => {
		addAccounts();
		await open('/transactions');
		await screen.findByText('No transactions yet');
		expect(screen.queryByText('Nothing found')).toBeNull();

		addBooks();
		await open('/transactions?q=submarine');
		await screen.findByText('Nothing found');
		expect(screen.queryByText('No transactions yet')).toBeNull();
		expect(listed()).toEqual([]);
	});

	it('does not look empty when it fails to load', async () => {
		addBooks();
		const stop = backend.failAll('GET', /\/transactions/, 'The disk is full');
		await open('/transactions');
		await findAlert('The disk is full');
		expect(document.body).not.toHaveTextContent(/No transactions yet|Nothing found/);

		stop();
		await press('Try again');
		await waitFor(() => expect(listed()).toHaveLength(4));
		expect(screen.queryByRole('alert')).toBeNull();
	});
});

describe('"Show older"', () => {
	/** "Shop 1." to "Shop 101.", two on each day, and as many others between them. */
	function addShops(): void {
		addAccounts();
		for (let number = 1; number <= 101; number++) {
			const date = new Date(Date.UTC(2026, 9, 1 + number / 2)).toISOString().slice(0, 10);
			for (const [payee, category] of [
				[`Shop ${number}.`, 'Household'],
				[`Cafe ${number}.`, 'Clothes']
			]) {
				transactions.add(
					`${date} * ${payee}\n    Expenses:${category}  ${number}.00 USD\n    Assets:Ally Bank:Checking`
				);
			}
		}
	}

	// Asking for each row by its role takes long with so many.
	const shown = () =>
		(document.querySelector('table')?.textContent?.match(/(Shop|Cafe) \d+\./g) ?? []).filter(
			(name, index, names) => names.indexOf(name) === index
		);
	const shops = (from: number, to: number) =>
		Array.from({ length: from - to + 1 }, (_, index) => `Shop ${from - index}.`);

	it('adds the older ones of a search, also after it failed once', async () => {
		addShops();
		await openList('/transactions?q=shop');
		expect(shown()).toEqual(shops(101, 2));

		backend.failNext('GET', /before=/, 'The disk is full');
		await press('Show older');
		await findAlert('The disk is full');
		expect(shown()).toEqual(shops(101, 2));

		await press('Show older');
		await waitFor(() => expect(shown()).toEqual(shops(101, 1)));
		expect(offersOlder(), 'nothing is older').toBe(false);
	});

	it('keeps the older ones when one of them gets another category', async () => {
		addShops();
		await openList('/transactions?q=shop');
		await press('Show older');
		await waitFor(() => expect(shown()).toContain('Shop 1.'));

		await choose(picker('Shop 1., Oct 1'), 'Clothes');
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();

		expect(shown()).toEqual(shops(101, 1));
		expect(picker('Shop 1., Oct 1')).toHaveDisplayValue('Clothes');
	});

	it('does not add to another search', async () => {
		addShops();
		await openList('/transactions?q=shop');
		const release = backend.hold('GET', /before=/);
		await press('Show older');
		await waitFor(() => expect(backend.reads.at(-1)).toContain('before='));

		await search('"cafe 7."');
		await waitFor(() => expect(shown()).toEqual(['Cafe 7.']));
		release();
		await settle();

		expect(shown()).toEqual(['Cafe 7.']);
		expect(offersOlder()).toBe(false);
	});
});

describe('searching', () => {
	it('keeps the search in the address, so that a link opens it and Back leaves it', async () => {
		addBooks();
		transactions.add(
			'2026-12-22 * Pots & Pans\n    Expenses:Household  8.00 USD\n    Assets:Ally Bank:Checking'
		);
		await openList();
		const help = screen.getByRole('link', { name: 'Search help' });
		expect(help.getAttribute('href')).toMatch(/^https:\/\/hledger\.org\/.*quer/);

		await search('whole');
		await waitFor(() => expect(listed()).toEqual([WHOLE_FOODS, MARKET]));
		await search('"Pots & Pans"'); // which breaks an address that isn't encoded
		await waitFor(() => expect(listed()).toEqual(['Pots & Pans, Dec 22']));
		expect(searchBox()).toHaveValue('"Pots & Pans"');

		await openList('/transactions?q=whole+not:market');
		expect(listed()).toEqual([WHOLE_FOODS]);
		await waitFor(() => expect(searchBox()).toHaveValue('whole not:market'));

		await press('Clear search');
		await waitFor(() => expect(listed()).toHaveLength(5));
		expect(searched()).toBe('');
		expect(searchBox()).toHaveValue('');
	});

	it('says what hledger does not understand, and keeps what was typed', async () => {
		addBooks();
		await openList();

		await search('whole date:nonsense');
		await findAlert(BAD_DATE);
		expect(searchBox()).toHaveValue('whole date:nonsense');
		expect(document.body).not.toHaveTextContent(/No transactions yet|Nothing found/);

		await search('whole');
		await waitFor(() => expect(listed()).toEqual([WHOLE_FOODS, MARKET]));
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('shows the newest search when an older one is answered last', async () => {
		addBooks();
		await openList();
		const release = backend.hold('GET', /q=whole/);
		await startSearch('whole');
		await waitFor(() => expect(backend.reads.at(-1)).toContain('q=whole'));

		await search('rent');
		await waitFor(() => expect(listed()).toEqual([RENT]));
		release();
		await settle();

		expect(listed()).toEqual([RENT]);
		expect(searched()).toBe('rent');
		expect(searchBox()).toHaveValue('rent');
	});

	it('leaves what is typed while an answer is on its way', async () => {
		addBooks();
		await openList();
		const release = backend.hold('GET', /q=whole$/);
		await startSearch('whole');
		await waitFor(() => expect(backend.reads.at(-1)).toContain('q=whole'));

		await type(searchBox(), 'whole foods');
		release();
		await settle();

		expect(field('Search transactions')).toHaveValue('whole foods');
	});

	it('shows where hledger stopped, in a place the keyboard reaches', async () => {
		addBooks();
		await open('/transactions?q=expr:(a');

		await findAlertAsWritten(BAD_EXPRESSION);
		const said = screen
			.getAllByRole('alert')
			.flatMap((alert) => [alert, ...alert.querySelectorAll<HTMLElement>('*')])
			.filter((element) => element.textContent.includes(BAD_EXPRESSION));
		expect(said.some((element) => element.tabIndex === 0)).toBe(true);
	});

	it.each([
		{ q: '48.59', amount: '48.59', finds: ['Kiosk, Dec 22'] },
		{ q: '$500', amount: '500', finds: ['Landlord, Dec 21'] },
		{ q: '>500', amount: '500', finds: [RENT] }
	])('offers to search for the amount $q', async ({ q, amount, finds }) => {
		addBooks();
		for (const [date, payee, size] of [
			['2026-12-21', 'Landlord', '500.00'],
			['2026-12-22', 'Kiosk', '48.59']
		]) {
			transactions.add(
				`${date} * ${payee}\n    Expenses:Household  ${size} USD\n    Assets:Ally Bank:Checking`
			);
		}
		await open('/transactions');
		await search(q);
		await screen.findByText('Nothing found');

		const link = screen.getByRole('link', { name: /^Search for the amount / });
		if (q === '48.59') expect(link).toHaveAccessibleName('Search for the amount 48.59');
		else expect(link).toHaveAccessibleName(expect.stringContaining(amount));
		await pick(/^Search for the amount /);
		await waitFor(() => expect(listed()).toEqual(finds));
	});

	it('offers help when nothing is found, but no amount for what is none', async () => {
		addBooks();
		await open('/transactions?q=coffee+2');
		const nothing = await screen.findByText('Nothing found');

		expect(screen.queryByRole('link', { name: /amount/i })).toBeNull();
		const after = screen
			.getAllByRole('link', { name: 'Search help' })
			.filter((link) => nothing.compareDocumentPosition(link) & Node.DOCUMENT_POSITION_FOLLOWING);
		expect(after, 'below "Nothing found"').toHaveLength(1);
		expect(after[0]!.getAttribute('href')).toMatch(/^https:\/\/hledger\.org\/.*quer/);
	});

	it('marks the current view through To review, All and Back', async () => {
		addBooks();
		await openList();
		const all = () => screen.getByRole('link', { name: 'All' });
		const review = () => screen.getByRole('link', { name: '3 to review' });
		const current = () =>
			[all(), review()].filter((link) =>
				link.matches('[aria-current]:not([aria-current="false"])')
			);

		expect(current()).toEqual([all()]);
		await follow(review());

		expect(searched()).toBe('status:!');
		expect(listed()).toEqual([HARDWARE, WHOLE_FOODS, MARKET]);
		expect(current()).toEqual([review()]);

		await follow(all());
		expect(searched()).toBe('');
		expect(listed()).toEqual([RENT, HARDWARE, WHOLE_FOODS, MARKET]);
		expect(current()).toEqual([all()]);

		await goBack();
		expect(searched()).toBe('status:!');
		expect(current()).toEqual([review()]);
	});
});
