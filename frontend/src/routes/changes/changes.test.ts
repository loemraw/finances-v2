import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';
import {
	address,
	backend,
	changes,
	choose,
	expectAmount,
	field,
	findAlert,
	follow,
	hrefOf,
	listen,
	noField,
	open,
	optionsOf,
	outline,
	pathTo,
	press,
	rowOf,
	settle,
	textOf
} from '../accounts/testing/harness';
import { linksTo } from '../budgets/testing/helpers';
import { worth } from './testing/fake-changes';
import {
	addAccounts,
	addTwoDays,
	askedChange,
	because,
	CHECKING,
	chooseSince,
	expectDrawable,
	expectSaidOnce,
	from,
	hasTable,
	ofField,
	openChanges,
	otherDay,
	pickDay,
	priced,
	said,
	sinceField,
	table,
	TODAY,
	TWO_DAYS_AGO,
	VANGUARD
} from './testing/helpers';

const inMoney = (name: string) => textOf(rowOf(table('Money'), name));
const inPrices = (name: string) => textOf(rowOf(table('Prices'), name));

describe('why the net worth changed', () => {
	it('starts with the last two days, and says what it was, is and changed by', async () => {
		addTwoDays();
		await openChanges();

		expect(screen.getByRole('heading', { level: 1, name: 'What changed' })).toBeVisible();
		// It's already the 25th in UTC.
		expect(askedChange()).toEqual({ from: TWO_DAYS_AGO, to: TODAY });
		expect(sinceField()).toHaveDisplayValue('2 days ago');
		expect(field('Until')).toHaveValue(TODAY);
		expect(ofField()).toHaveDisplayValue('Net worth');
		expect(said()).toMatch(/\+\$346\.07\s*since Dec 22\b/);
		for (const amount of ['$325,640.12', '$325,986.19']) expectAmount(said(), amount);
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('says how much of it was money and how much prices, each with its sign', async () => {
		addTwoDays();
		await openChanges();

		expectAmount(textOf(document.body), '−$856.51');
		expectAmount(textOf(document.body), '+$1,202.58');
		expect(said()).not.toMatch(/not explained/i);
	});

	it.each([
		{
			money: '-856.51',
			prices: '1202.58',
			says: 'Prices +$1,202.58, money −$856.51',
			order: ['Prices', 'Money']
		},
		{
			money: '1202.58',
			prices: '-856.51',
			says: 'Money +$1,202.58, prices −$856.51',
			order: ['Money', 'Prices']
		},
		{
			money: '-1000',
			prices: '999.5',
			says: 'Money −$1,000.00, prices +$999.50',
			order: ['Money', 'Prices']
		},
		{
			money: '99.5',
			prices: '-100',
			says: 'Prices −$100.00, money +$99.50',
			order: ['Prices', 'Money']
		}
	])(
		'says right under the figure what it mostly was: $says',
		async ({ money, prices, says, order }) => {
			addAccounts();
			const change = {
				...from('1000', '346.07', '1346.07'),
				money: { total: money, reasons: [because('income', 'Income:Salary', money)] },
				prices: { total: prices, reasons: [priced('VTI', prices)] }
			};
			changes.between(TWO_DAYS_AGO, TODAY, change);
			changes.between(TWO_DAYS_AGO, TODAY, change, CHECKING);
			await openChanges();

			// Nothing is between the two, and each comma is next to its word.
			const isAsTold = () => {
				const words = said().replaceAll(' ,', ',');
				expect(words).toContain(`+$346.07 since Dec 22 ${says}`);
				const tables = screen.getAllByRole('table').map((one) => one.getAttribute('aria-label'));
				expect(tables.filter((name) => name === 'Money' || name === 'Prices')).toEqual(order);
			};
			isAsTold();
			await choose(ofField(), 'Checking');
			await settle();
			isAsTold();
		}
	);

	it('lists where money came from and went, in the order it was given', async () => {
		addTwoDays();
		await openChanges();

		expect(inMoney('Home: Mortgage')).toMatch(/Wells Fargo/);
		expectAmount(inMoney('Home: Mortgage'), '−$1,704.75');
		expectAmount(inMoney('Salary'), '+$1,000.00');
		expect(inMoney('Salary')).toMatch(/Acme Corp/);
		expectAmount(inMoney('Food: Groceries'), '−$96.40');
		expect(inMoney('Food: Groceries')).toMatch(/Whole Foods.*Trader Joe's/);
		expectAmount(inMoney('Unexplained changes'), '−$65.36');
		expectAmount(inMoney('Added accounts'), '+$10.00');
		const names = ['Mortgage', 'Salary', 'Groceries', 'Unexplained changes', 'Added accounts'];
		expect(outline(table('Money'), names)).toEqual(names);
		expect(textOf(table('Money'))).not.toMatch(/Expenses|Income|Equity|Opening/);
	});

	it.each([
		['Home: Mortgage', 'Expenses:Home:Mortgage'],
		['Salary', 'Income:Salary'],
		['Food: Groceries', 'Expenses:Food:Groceries'],
		['Unexplained changes', 'Equity:Unexplained changes'],
		['Added accounts', 'Equity:Opening balances']
	])('links %s to its transactions', async (name, account) => {
		addTwoDays();
		await openChanges();

		const query = changes.queryOf(account, TWO_DAYS_AGO, TODAY);
		expect(linksTo(query, rowOf(table('Money'), name))).not.toEqual([]);
		expect(linksTo(query)).toHaveLength(linksTo(query, table('Money')).length);
	});

	it('lists what prices did to each asset, from what to what, and how much is held', async () => {
		addTwoDays();
		await openChanges();

		const fund = inPrices('+$1,026.66');
		expect(fund).toMatch(/VTI|Total Market Fund/);
		expect(fund).toMatch(/\$310\.20.*\$317\.43/);
		expect(fund).toMatch(/(?<![\d.,])142(?![\d.,]\d)/);
		expect(fund).not.toContain('Got its first price');

		const coin = inPrices('+$175.92');
		expect(coin).toMatch(/BTC|Bitcoin/);
		expect(coin).toContain('Got its first price');
		expect(coin).toContain('0.0021');
		expect(coin).toContain('$317.43');
		expect(coin).not.toMatch(/null|\$0\.00|No price/);
		expect(textOf(table('Prices'))).not.toMatch(/counted/);
	});

	it.each([
		['bought', '-250', '12', '−$250.00'],
		['sold', '250', '0', '+$250.00']
	])(
		'says why something without any price is there when it was %s',
		async (_, effect, held, says) => {
			addTwoDays();
			backend.addAsset('XAU', 'Gold');
			const coins = priced('XAU', effect, { quantity: held, from_price: null, to_price: null });
			changes.between(TWO_DAYS_AGO, TODAY, {
				...from('1000', effect, '1000'),
				change: worth(effect, ['XAU']),
				prices: { total: effect, reasons: [coins, priced('VTI', '10')] }
			});
			await openChanges();

			const gold = inPrices(says);
			expect(gold).toMatch(/XAU|Gold/);
			expect(gold).toMatch(/It has no price, so only the money paid or received for it counts/);
			expect(gold).not.toMatch(/null|\$0\.00|→|Got its first price|isn['’]t counted/);
			if (held !== '0') expect(gold).toMatch(/(?<![\d.,])12(?![\d.,]\d)/);
			expect(inPrices('+$10.00')).not.toMatch(/no price|counted/i);
		}
	);

	it('says what was lost with a minus sign, and never with a plus sign', async () => {
		addAccounts();
		changes.between(TWO_DAYS_AGO, TODAY, {
			...from('1000', '-346.07', '653.93'),
			money: {
				total: '-96.4',
				reasons: [because('spending', 'Expenses:Food:Groceries', '-96.4')]
			},
			prices: { total: '-249.67', reasons: [priced('VTI', '-249.67', { to_price: '308.44' })] }
		});
		await openChanges();

		expect(said()).toMatch(/−\$346\.07\s*since Dec 22\b/);
		expectAmount(textOf(document.body), '−$96.40');
		expectAmount(textOf(document.body), '−$249.67');
		expectAmount(inPrices('$308.44'), '−$249.67');
		expect(textOf(document.body)).not.toMatch(/\+|--|−−|−-/);
	});

	it('takes every figure from the server, also when they do not fit together', async () => {
		addAccounts();
		changes.between(TWO_DAYS_AGO, TODAY, {
			...from('100', '7.77', '200'),
			money: {
				total: '3.33',
				reasons: [
					because('spending', 'Expenses:Rent', '-5.5'),
					because('spending', 'Expenses:Trips', '-2.25')
				]
			},
			prices: { total: '50.05', reasons: [priced('VTI', '1.11', { quantity: '10' })] }
		});
		await openChanges();

		const all = textOf(document.body);
		for (const amount of ['+$7.77', '$100.00', '$200.00', '+$3.33', '+$50.05']) {
			expectAmount(all, amount);
		}
		expectAmount(inPrices('VTI'), '+$1.11');
		// End minus start, money and prices, the reasons, the price times what is held, and what is left.
		for (const sum of ['53.38', '7.75', '1.16', '72.30', '46.62', '45.61', '11.08']) {
			expect(all, 'something the page worked out').not.toContain(sum);
		}
		expect(all, 'end minus start').not.toContain('+$100.00');
		expect(all).not.toMatch(/not explained/i);
	});

	it.each([
		['USD', '0.01', '$0.01'],
		['USD', '-12.34', '−$12.34'],
		['USD', '0.0049', null],
		['USD', '-0.004', null],
		['USD', null, null],
		['JPY', '1', '¥1'],
		['JPY', '-0.4', null]
	])('says what is not explained, in %s: %s', async (main, rest, amount) => {
		addAccounts();
		if (main !== 'USD') backend.addAsset(main);
		backend.main = main;
		changes.between(TWO_DAYS_AGO, TODAY, {
			...from('100', '10', '110'),
			money: { total: '10', reasons: [because('income', 'Income:Salary', '10')] },
			not_explained: rest
		});
		await openChanges();

		const all = textOf(document.body);
		if (amount === null) return expect(all).not.toMatch(/not explained/i);
		expect(all).toMatch(/Not explained/);
		expect(all).toMatch(/don['’]t balance within these days/);
		expectAmount(all, amount.startsWith('−') ? amount : `+${amount}`);
		expect(screen.queryByRole('alert'), 'it is no failure').toBeNull();
	});

	it('names what has no price, instead of counting it as nothing', async () => {
		addAccounts();
		backend.addAsset('JPY', 'Japanese Yen');
		backend.addAsset('XAU', 'Gold');
		changes.between(TWO_DAYS_AGO, TODAY, {
			start: worth('100', ['JPY']),
			end: worth('150', ['JPY', 'XAU']),
			change: worth('50', ['JPY', 'XAU'])
		});
		await openChanges();

		expectAmount(said(), '+$50.00');
		expect(said()).toMatch(/JPY|Japanese Yen/);
		expect(said()).toMatch(/XAU|Gold/);
		expect(said()).toMatch(/no price/i);
	});

	it('says that there is no price when nothing has one', async () => {
		addAccounts();
		backend.addAsset('XAU', 'Gold');
		const nothing = worth(null, ['XAU']);
		changes.between(TWO_DAYS_AGO, TODAY, {
			...{ start: nothing, end: nothing, change: nothing },
			money: { total: '5', reasons: [] },
			prices: { total: '6', reasons: [] }
		});
		await openChanges();

		expect(said()).toMatch(/no price/i);
		expect(said()).toMatch(/XAU|Gold/);
		expect(said()).not.toMatch(/\$0\.00|null|NaN/);
	});

	it.each([
		['is all that moved', ['XAU'], /Nothing that has a price came in or went out/],
		['is not there', [], /No money came in or went out/]
	])('says what is true of money when something without a price %s', async (_, missing, words) => {
		addAccounts();
		backend.addAsset('XAU', 'Gold');
		changes.between(TWO_DAYS_AGO, TODAY, { change: worth('0', missing) });
		await openChanges();

		expect(said()).toMatch(words);
		if (missing.length > 0) expect(said()).not.toMatch(/no money/i);
	});

	it('is no failure when nothing happened, and has no sign', async () => {
		addAccounts();
		await openChanges();

		expectAmount(said(), '$1,000.00');
		expect(said()).not.toMatch(/[+−]\s?\$|null|undefined/);
		expect(screen.queryByRole('alert')).toBeNull();
		expect(sinceField()).toBeEnabled();
		for (const name of ['Money', 'Prices'] as const) {
			if (hasTable(name)) expect(textOf(table(name))).not.toMatch(/[+−]\s?\$/);
		}
	});
});

describe('choosing what to ask', () => {
	const CHOICES: [name: string, before: string, start: string][] = [
		['Yesterday', 'The day before', '2026-12-23'],
		['2 days ago', '2 days before', '2026-12-22'],
		['A week ago', 'A week before', '2026-12-17'],
		['A month ago', 'A month before', '2026-11-24'],
		['3 months ago', '3 months before', '2026-09-24'],
		['A year ago', 'A year before', '2025-12-24']
	];

	it.each(CHOICES)('asks since %s', async (name, _, start) => {
		addTwoDays();
		changes.between(start, TODAY, from('40', '2.5', '42.5'));
		await openChanges();
		if (name !== '2 days ago') await chooseSince(name);
		else await chooseSince('A week ago').then(() => chooseSince(name));

		expect(askedChange()).toEqual({ from: start, to: TODAY });
		expect(sinceField()).toHaveDisplayValue(name);
		expectAmount(said(), '+$2.50');
		expect(said()).toMatch(start < '2026' ? /since Dec 24, 2025/ : /since (Dec|Nov|Sep) \d+/);
		expect(said()).not.toContain('346.07');
	});

	it('offers these and any other day', async () => {
		addTwoDays();
		await openChanges();
		expect(optionsOf(sinceField())).toEqual([...CHOICES.map(([name]) => name), 'Another day…']);
	});

	it('says from when it counts when "Until" is not today, and keeps the length', async () => {
		addTwoDays();
		changes.between('2026-12-08', '2026-12-10', from('70', '-0.5', '69.5'));
		await openChanges();
		await pickDay(field('Until'), '2026-12-10');

		expect(askedChange()).toEqual({ from: '2026-12-08', to: '2026-12-10' });
		expect(sinceField()).toHaveDisplayValue('2 days before');
		expect(optionsOf(sinceField())).toEqual([...CHOICES.map(([, name]) => name), 'Another day…']);
		expectAmount(said(), '−$0.50');

		await chooseSince('A month before');
		expect(askedChange()).toEqual({ from: '2026-11-10', to: '2026-12-10' });
		await pickDay(field('Until'), TODAY);
		expect(askedChange()).toEqual({ from: '2026-11-24', to: TODAY });
		expect(sinceField()).toHaveDisplayValue('A month ago');
	});

	it.each([
		['2027-03-31', 'A month before', '2027-02-28'],
		['2027-05-31', '3 months before', '2027-02-28'],
		['2028-02-29', 'A year before', '2027-02-28'],
		['2027-01-01', 'The day before', '2026-12-31'],
		['2027-03-15', '2 days before', '2027-03-13'], // over the change of the clocks
		['2026-11-02', 'The day before', '2026-11-01']
	])('counts back from %s: %s', async (until, name, start) => {
		vi.setSystemTime(new Date('2028-06-15T16:00:00Z'));
		addTwoDays();
		await openChanges();
		await pickDay(field('Until'), until);
		await chooseSince(name);
		expect(askedChange()).toEqual({ from: start, to: until });
	});

	it('takes any other day', async () => {
		addTwoDays();
		changes.between('2026-10-05', TODAY, from('30', '12', '42'));
		await openChanges();
		await pickDay(await otherDay(), '2026-10-05');

		expect(askedChange()).toEqual({ from: '2026-10-05', to: TODAY });
		expect(said()).toMatch(/\+\$12\.00\s*since Oct 5\b/);
		expect(sinceField()).toHaveDisplayValue('Another day…');
	});

	it('answers for more than a year too, without asking for more days than there are', async () => {
		addTwoDays();
		changes.between('2023-12-24', TODAY, from('30', '12', '42'));
		await openChanges();
		await pickDay(await otherDay(), '2023-12-24');

		expect(askedChange()).toEqual({ from: '2023-12-24', to: TODAY });
		expectAmount(said(), '+$12.00');
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it.each([
		{ what: 'on the same day', day: TODAY },
		{ what: 'after the end', day: '2026-12-25' }
	])('says that a period can not start $what, and goes on from there', async ({ day }) => {
		addTwoDays();
		changes.between('2026-12-20', TODAY, from('40', '2.5', '42.5'));
		await openChanges();
		await pickDay(await otherDay(), day);

		const isRefused =
			screen.queryAllByRole('alert').length > 0 ||
			document.querySelector('[aria-invalid="true"]') !== null;
		expect(isRefused, 'it says what is wrong').toBe(true);

		const [input] = [...document.querySelectorAll<HTMLInputElement>('input[type="date"]')].filter(
			(one) => one !== field('Until')
		);
		await pickDay(input!, '2026-12-20');
		expectAmount(said(), '+$2.50');
		expect(screen.queryByRole('alert')).toBeNull();
		expect(document.querySelector('[aria-invalid="true"]')).toBeNull();
	});

	it('answers for one account, where moves to and from others are reasons', async () => {
		addTwoDays();
		changes.between(
			TWO_DAYS_AGO,
			TODAY,
			{
				...from('900', '-400', '500'),
				money: {
					total: '-400',
					reasons: [
						because('account', 'Assets:Ally Bank:Savings', '-500'),
						because('account', 'Assets:Vanguard:Brokerage', '100')
					]
				}
			},
			CHECKING
		);
		await openChanges();
		await choose(ofField(), 'Checking');
		await settle();

		expect(askedChange()).toEqual({ from: TWO_DAYS_AGO, to: TODAY, account: CHECKING });
		expect(ofField()).toHaveDisplayValue('Checking');
		expect(said()).toMatch(/−\$400\.00\s*since Dec 22\b/);
		for (const amount of ['$900.00', '$500.00']) expectAmount(said(), amount);
		expectAmount(inMoney('Savings'), '−$500.00');
		expectAmount(inMoney('Brokerage'), '+$100.00');
		expect(textOf(table('Money'))).not.toMatch(/Assets|Vanguard:/);

		await chooseSince('A week ago');
		expect(askedChange(), 'the account stays').toMatchObject({
			from: '2026-12-17',
			account: CHECKING
		});
		await choose(ofField(), 'Net worth');
		await settle();
		expect(askedChange()).toEqual({ from: '2026-12-17', to: TODAY });
	});

	describe('a transaction that is split between several places', () => {
		const SALARY = 'Income:Salary';
		const SAVINGS = 'Assets:Ally Bank:Savings';
		type Part = [
			kind: 'income' | 'spending' | 'account',
			name: string,
			effect: string,
			who: string
		];

		/** Opens what happened to Checking, or to the net worth. */
		async function openWith(
			parts: Part[],
			split: string[],
			account: string | null = CHECKING,
			total = '2400'
		): Promise<void> {
			addTwoDays();
			const reasons = parts.map(([kind, name, effect, who]) => because(kind, name, effect, [who]));
			const says = { ...from('100', '2400', '2500'), money: { total, reasons, split } };
			changes.between(TWO_DAYS_AGO, TODAY, says, account);
			await openChanges();
			if (account !== null) {
				await choose(ofField(), 'Checking');
				await settle();
			}
			expect(table('Money')).toBeVisible();
		}

		it('is explained for one account, with all of its parts', async () => {
			await openWith(
				[
					['income', SALARY, '3000', 'Acme payroll'],
					['account', VANGUARD, '-600', 'Acme payroll'],
					['spending', 'Expenses:Food', '-20', 'Corner Market']
				],
				['Acme payroll']
			);
			expect(said()).toMatch(
				/Acme payroll was split between several places\. All of its parts are listed, and together they['’]re what came in or went out here\./
			);
			expect(said()).not.toContain('Corner Market');
			for (const amount of ['+$3,000.00', '−$600.00']) {
				expectAmount(textOf(table('Money')), amount);
			}
		});

		it('is explained for each of several', async () => {
			await openWith(
				[
					['income', SALARY, '3000', 'Acme payroll'],
					['income', 'Income:Side jobs', '500', 'Night School'],
					['account', VANGUARD, '-600', 'Acme payroll'],
					['account', SAVINGS, '-50', 'Night School']
				],
				['Acme payroll', 'Night School']
			);
			expect(said()).toContain('split between several places');
			for (const payee of ['Acme payroll', 'Night School']) expect(said()).toContain(payee);
		});

		it.each([
			['what came in here', '2400', '3000', '-600'],
			['what went out here', '-800', '100', '-900']
		])('says which way it went when it is all there is: %s', async (way, total, more, less) => {
			await openWith(
				[
					['income', SALARY, more, 'Acme payroll'],
					['account', VANGUARD, less, 'Acme payroll']
				],
				['Acme payroll'],
				CHECKING,
				total
			);
			expect(said()).toMatch(
				new RegExp(`Acme payroll was split between several places\\. .* they['’]re ${way}\\.`)
			);
		});

		it.each([
			{ what: 'a purchase and a refund at one shop', account: CHECKING },
			{ what: 'the net worth, which has all of it', account: null }
		])('is no matter for $what', async ({ account }) => {
			await openWith(
				[
					['spending', 'Expenses:Food', '-600', 'Corner Market'],
					['spending', 'Expenses:Household', '3000', 'Corner Market']
				],
				[],
				account
			);
			expect(said()).not.toMatch(/\bsplit\b|Corner Market/);
		});
	});

	it('tells accounts of the same name apart', async () => {
		addTwoDays();
		const other = backend.addAccount({ name: 'Checking', bank: 'Chase' });
		await openChanges();

		const [, ...names] = optionsOf(ofField());
		expect(new Set(names).size).toBe(names.length);
		await choose(
			ofField(),
			names.find((name) => name.includes('Chase'))!
		);
		await settle();
		expect(askedChange()).toMatchObject({ account: other.id });
	});

	it('keeps what was chosen in the address, for Back and for a link', async () => {
		addTwoDays();
		changes.between('2026-12-03', '2026-12-10', from('70', '-0.5', '69.5'), CHECKING);
		await openChanges();
		const start = address();
		await pickDay(field('Until'), '2026-12-10');
		await chooseSince('A week before');
		await choose(ofField(), 'Checking');
		await settle();
		const later = address();
		expect(later).not.toBe(start);

		await open(start);
		await settle();
		expect(sinceField()).toHaveDisplayValue('2 days ago');
		expect(field('Until')).toHaveValue(TODAY);
		expect(ofField()).toHaveDisplayValue('Net worth');
		expectAmount(said(), '+$346.07');

		await open(later);
		await settle();
		expect(askedChange()).toEqual({ from: '2026-12-03', to: '2026-12-10', account: CHECKING });
		expect(sinceField()).toHaveDisplayValue('A week before');
		expect(field('Until')).toHaveValue('2026-12-10');
		expect(ofField()).toHaveDisplayValue('Checking');
		expectAmount(said(), '−$0.50');
	});

	it('shows what was chosen last when an earlier answer takes longer', async () => {
		addTwoDays();
		changes.between('2026-12-17', TODAY, from('40', '2.5', '42.5'));
		changes.between('2026-11-24', TODAY, from('50', '3.75', '53.75'));
		await openChanges();
		const release = backend.hold('GET', /\/api\/changes\?.*from=2026-12-17/);
		await choose(sinceField(), 'A week ago');
		await choose(sinceField(), 'A month ago');
		await waitFor(() => expectAmount(said(), '+$3.75'));
		release();
		await settle();

		expectAmount(said(), '+$3.75');
		expect(said()).not.toContain('2.50');
		expect(sinceField()).toHaveDisplayValue('A month ago');
	});

	it('leaves the focus on the field where something was chosen', async () => {
		addTwoDays();
		await openChanges();
		await chooseSince('A week ago');
		expect(sinceField()).toHaveFocus();
		await choose(ofField(), 'Checking');
		await settle();
		expect(ofField()).toHaveFocus();
	});
});

describe('what a screen reader says by itself', () => {
	/** Two periods and an account besides the usual ones, each with a figure of its own. */
	async function openAndListen(): Promise<string[]> {
		addTwoDays();
		changes.between('2026-12-17', TODAY, from('40', '2.5', '42.5'));
		changes.between('2026-12-18', '2026-12-20', from('70', '-0.5', '69.5'));
		changes.between(TWO_DAYS_AGO, TODAY, from('900', '-400', '500'), CHECKING);
		changes.between('2026-11-24', TODAY, from('5', '346.07', '351.07'));
		await openChanges();
		return listen();
	}

	it.each([
		{ what: 'a day', figure: '+$2.50', act: () => chooseSince('A week ago') },
		{ what: 'the last day', figure: '−$0.50', act: () => pickDay(field('Until'), '2026-12-20') },
		{ what: 'an account', figure: '−$400.00', act: () => choose(ofField(), 'Checking') },
		{
			what: 'a day since which it is the same',
			figure: '+$346.07',
			act: () => chooseSince('A month ago')
		}
	])('is the new figure, once, after choosing $what', async ({ figure, act }) => {
		const heard = await openAndListen();
		await act();
		await settle();
		expectAmount(said(), figure);
		expectSaidOnce(heard, figure);
	});

	it('is said again when it stays the same for another day', async () => {
		const heard = await openAndListen();
		changes.between('2025-12-24', TODAY, from('5', '346.07', '351.07'));
		await chooseSince('A month ago');
		heard.length = 0;
		await chooseSince('A year ago');
		expectSaidOnce(heard, '+$346.07');
	});

	it('is only what was chosen last when someone was faster than the server', async () => {
		const heard = await openAndListen();
		const release = backend.hold('GET', /\/api\/changes\?.*from=2026-12-17/);
		await choose(sinceField(), 'A week ago');
		await choose(sinceField(), 'A month ago');
		release();
		await settle();
		expectSaidOnce(heard, '+$346.07');
		expect(heard.join()).not.toContain('2.50');
	});

	it('is not the figure once more after a link, where the focus is on it already', async () => {
		addTwoDays();
		changes.between('2026-12-14', '2026-12-15', from('40', '1.25', '41.25'));
		await openChanges();
		const heard = listen();
		await follow(within(rowOf(table('Day by day'), 'Dec 15')).getByRole('link'));
		expect(textOf(document.activeElement!)).toContain('+$1.25');
		expect(document.activeElement).not.toBe(document.body);
		expect(heard.join()).not.toContain('1.25');
	});
});

describe('the day on the server', () => {
	// It's the 24th in the browser.
	it.each([
		{ where: 'ahead', day: '2026-12-25', before: '2026-12-23' },
		{ where: 'behind', day: '2026-12-23', before: '2026-12-21' }
	])('is what counts as today when it is $where', async ({ day, before }) => {
		addTwoDays();
		backend.serverDay = day;
		changes.between(before, day, from('70', '-0.5', '69.5'));
		await openChanges();

		expect(askedChange()).toEqual({ from: before, to: day });
		expect(sinceField()).toHaveDisplayValue('2 days ago');
		expect(field('Until')).toHaveValue(day);
		expectAmount(said(), '−$0.50');
	});
});

describe('getting there', () => {
	it('is in the navigation, as the page that is open', async () => {
		addTwoDays();
		await openChanges(true);
		const navigation = screen.getByRole('navigation', { name: 'Primary' });
		const link = within(navigation).getByRole('link', { name: 'What changed' });
		expect(link).toHaveAttribute('aria-current', 'page');
	});

	it('is next to the net worth on Accounts', async () => {
		addTwoDays();
		await open('/accounts');
		const [link, ...more] = screen
			.getAllByRole('link', { name: /what changed/i })
			.filter((one) => !one.closest('table'));
		expect(more).toEqual([]);
		await open(hrefOf(link!)!);
		await settle();

		expect(askedChange()).toEqual({ from: TWO_DAYS_AGO, to: TODAY });
		expect(ofField()).toHaveDisplayValue('Net worth');
		expectAmount(said(), '+$346.07');
	});

	it.each([
		['Checking', CHECKING],
		['Brokerage', 'Assets:Vanguard:Brokerage']
	])('is on the page of an account: %s', async (name, id) => {
		addTwoDays();
		changes.between(TWO_DAYS_AGO, TODAY, from('70', '-0.5', '69.5'), id);
		await open(pathTo(id));
		const link = await screen.findByRole('link', { name: /what changed/i });
		await open(hrefOf(link)!);
		await settle();

		expect(askedChange()).toEqual({ from: TWO_DAYS_AGO, to: TODAY, account: id });
		expect(ofField()).toHaveDisplayValue(name);
		expectAmount(said(), '−$0.50');
	});

	it('is on the page of an account that holds nothing', async () => {
		addTwoDays();
		const id = 'Assets:Ally Bank:Savings';
		await open(pathTo(id));
		const link = await screen.findByRole('link', { name: /what changed/i });
		expect(hrefOf(link)).toBe(`/changes?${new URLSearchParams({ of: id })}`);
	});
});

describe('when something is missing', () => {
	it('needs a main asset, and links to where to choose it', async () => {
		addTwoDays();
		backend.main = null;
		await openChanges();

		expect(screen.getByRole('heading', { level: 1, name: 'What changed' })).toBeVisible();
		expect(document.body).toHaveTextContent(/main asset/i);
		const links = screen.getAllByRole('link').map((link) => hrefOf(link) ?? '');
		expect(links.some((href) => /^\/accounts\b/.test(href))).toBe(true);
		expect(screen.queryByRole('button', { name: 'Try again' }), 'it is no failure').toBeNull();
		expect(said()).not.toContain('$');
	});

	it('works without an everyday account', async () => {
		addTwoDays();
		for (const account of backend.accounts) account.everyday = false;
		await openChanges();
		expectAmount(said(), '+$346.07');
	});

	it('says why the change could not be loaded, shows no figures for it, and tries again', async () => {
		addTwoDays();
		const stop = backend.failAll('GET', /\/api\/changes\?/, 'The disk is full');
		await openChanges();
		await findAlert('The disk is full');

		expect(said()).not.toMatch(/\$0\.00|346\.07|nothing changed/i);
		expect(hasTable('Money')).toBe(false);
		expect(table('Day by day'), 'the others are there').toBeVisible();

		stop();
		await press('Try again');
		await waitFor(() => expectAmount(said(), '+$346.07'));
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('says what is wrong with the books', async () => {
		addTwoDays();
		backend.problem = 'hledger: Error: 2026.journal:12';
		await openChanges();
		await findAlert('2026.journal:12');
	});

	it('says so when an address is about an account that is gone', async () => {
		addTwoDays();
		await openChanges();
		await choose(ofField(), 'Savings');
		await settle();
		const link = address();
		await openChanges();
		backend.accounts = backend.accounts.filter((account) => account.name !== 'Savings');
		await open(link);
		await settle();

		await findAlert('There is no account called Assets:Ally Bank:Savings');
		expect(said()).not.toContain('346.07');
		// It's either the picker or a link that leads on from here.
		if (noField('Of')) {
			const [path] = link.split('?');
			const onward = screen.getAllByRole('link').filter((one) => hrefOf(one) === path);
			expect(onward, 'a way on').toHaveLength(1);
			await open(path!);
		} else await choose(ofField(), 'Net worth');
		await settle();
		expectAmount(said(), '+$346.07');
		expectDrawable();
	});
});
