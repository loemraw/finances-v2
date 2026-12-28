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
	choosePeriod,
	customFrom,
	drawing,
	expectDrawable,
	expectSaidOnce,
	from,
	hasTable,
	openChanges,
	openTwoDays,
	periodField,
	pickDay,
	priced,
	said,
	table,
	TODAY,
	TWO_DAYS_AGO,
	VANGUARD,
	viewField
} from './testing/helpers';

const inMoney = (name: string) => textOf(rowOf(table('Money'), name));
const inPrices = (name: string) => textOf(rowOf(table('Prices'), name));

describe('why the net worth changed', () => {
	it('says what it was, is and changed by for an explicit two-day link', async () => {
		addTwoDays();
		await openTwoDays();

		expect(screen.getByRole('heading', { level: 1, name: 'What changed' })).toBeVisible();
		// It's already the 25th in UTC.
		expect(askedChange()).toEqual({ from: TWO_DAYS_AGO, to: TODAY });
		expect(periodField()).toHaveDisplayValue('2 days');
		expect(field('Ending')).toHaveValue(TODAY);
		expect(viewField()).toHaveDisplayValue('Net worth');
		expect(said()).toMatch(/\+\$346\.07.{0,10}Dec 22.{1,10}Dec 24\b/);
		for (const amount of ['$325,640.12', '$325,986.19']) expectAmount(said(), amount);
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('says how much of it was money and how much prices, each with its sign', async () => {
		addTwoDays();
		await openTwoDays();

		expectAmount(textOf(document.body), '−$856.51');
		expectAmount(textOf(document.body), '+$1,202.58');
		expect(said()).not.toMatch(/not explained/i);
	});

	it.each([
		{ money: '-856.51', prices: '1202.58', says: /Prices.*\+\$1,202\.58.*Money.*−\$856\.51/i },
		{ money: '1202.58', prices: '-856.51', says: /Prices.*−\$856\.51.*Money.*\+\$1,202\.58/i }
	])('puts Prices before Money, even when Money moved more', async ({ money, prices, says }) => {
		addAccounts();
		const change = {
			...from('1000', '346.07', '1346.07'),
			money: { total: money, reasons: [because('income', 'Income:Salary', money)] },
			prices: { total: prices, reasons: [priced('VTI', prices)] }
		};
		changes.between(TWO_DAYS_AGO, TODAY, change);
		changes.between(TWO_DAYS_AGO, TODAY, change, CHECKING);
		await openTwoDays();

		const checkOrder = () => {
			expect(said()).toMatch(says);
			expect(table('Prices').compareDocumentPosition(table('Money'))).toBe(
				Node.DOCUMENT_POSITION_FOLLOWING
			);
		};
		checkOrder();
		await choose(viewField(), 'Checking');
		await settle();
		checkOrder();
	});

	it('lists where money came from and went, in the order it was given', async () => {
		addTwoDays();
		await openTwoDays();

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
		await openTwoDays();

		const query = changes.queryOf(account, TWO_DAYS_AGO, TODAY);
		expect(linksTo(query, rowOf(table('Money'), name))).not.toEqual([]);
		expect(linksTo(query)).toHaveLength(linksTo(query, table('Money')).length);
	});

	it('lists what prices did to each asset, from what to what, and how much is held', async () => {
		addTwoDays();
		await openTwoDays();

		const fund = inPrices('+$1,026.66');
		expect(fund).toMatch(/VTI|Total Market Fund/);
		expect(fund).toMatch(/\$310\.20.*\$317\.43/);
		expect(fund).toMatch(/(?<![\d.,])142(?![\d.,]\d)/);
		expect(fund).not.toContain('Got its first price');

		const coin = inPrices('+$175.92');
		expect(coin).toMatch(/BTC|Bitcoin/);
		expect(coin).toContain('Got its first price');
		expect(coin).toMatch(/[–—]/);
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
			const coins = priced('XAU', effect, {
				quantity: held,
				from_price: null,
				to_price: null,
				price_change_percent: null
			});
			changes.between(TWO_DAYS_AGO, TODAY, {
				...from('1000', effect, '1000'),
				change: worth(effect, ['XAU']),
				prices: { total: effect, reasons: [coins, priced('VTI', '10')] }
			});
			await openTwoDays();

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
		await openTwoDays();

		expect(said()).toMatch(/−\$346\.07.{0,10}Dec 22\b/);
		expectAmount(textOf(document.body), '−$96.40');
		expectAmount(textOf(document.body), '−$249.67');
		expectAmount(inPrices('$308.44'), '−$249.67');
		expect(textOf(document.body)).not.toMatch(/\+\$|--|−−|−-/);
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
		await openTwoDays();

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
		await openTwoDays();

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
		await openTwoDays();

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
		await openTwoDays();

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
		await openTwoDays();

		expect(said()).toMatch(words);
		if (missing.length > 0) expect(said()).not.toMatch(/no money/i);
	});

	it('is no failure when nothing happened, and has no sign', async () => {
		addAccounts();
		await openTwoDays();

		expectAmount(said(), '$1,000.00');
		expect(said()).not.toMatch(/[+−]\s?\$|null|undefined/);
		expect(screen.queryByRole('alert')).toBeNull();
		expect(periodField()).toBeEnabled();
		for (const name of ['Money', 'Prices'] as const) {
			if (hasTable(name)) expect(textOf(table(name))).not.toMatch(/[+−]\s?\$/);
		}
	});
});

describe('price changes and their effects', () => {
	function addPrices(): void {
		addAccounts();
		backend.addAsset('BTC', 'Bitcoin');
		backend.addAsset('BND', 'Total Bond Market');
		backend.addAsset('XAU', 'Gold');
		const prices = {
			total: '-49.5',
			reasons: [
				priced('VTI', '-50', {
					quantity: '0',
					price_change_percent: '3.25'
				}),
				priced('BTC', '2.5', {
					quantity: '0.002156789012',
					from_price: '20',
					to_price: '19.8',
					price_change_percent: '-1.00'
				}),
				priced('BND', '0', {
					quantity: '12',
					from_price: '50',
					to_price: '50',
					price_change_percent: '0.00'
				}),
				priced('XAU', '-2', {
					quantity: '1.25',
					from_price: '0',
					to_price: '10',
					price_change_percent: null
				})
			]
		};
		changes.between(TWO_DAYS_AGO, TODAY, { prices });
		changes.between('2026-12-17', TODAY, { prices });
	}

	const headers = () => within(table('Prices')).getAllByRole('columnheader').map(textOf);

	it('shows exact holdings, unit prices, and percentages and effects with independent signs', async () => {
		addPrices();
		await openTwoDays();

		expect(headers()).toEqual([
			'Asset',
			'Held',
			'Start price',
			'End price',
			'Price change',
			'Effect'
		]);
		const fund = inPrices('VTI');
		expect(fund).toMatch(/\b0\b.*\$310\.20.*\$317\.43.*\+3\.25%/);
		expectAmount(fund, '−$50.00');
		const bitcoin = inPrices('BTC');
		expect(bitcoin).toContain('0.002156789012');
		expect(bitcoin).toMatch(/[−-]1\.00%/);
		expectAmount(bitcoin, '+$2.50');
		const bonds = inPrices('BND');
		expect(bonds).toMatch(/(?<![+−-])\b0\.00%/);
		expect(bonds).not.toMatch(/[+−-]\s*0\.00%|[+−-]\s*\$0\.00/);
		const gold = inPrices('XAU');
		expect(gold).toMatch(/[–—]/);
		expect(gold).not.toMatch(/%|NaN|Infinity|null/);
	});

	it('keeps the start price under End price in Compact while browsing and changing the period', async () => {
		addPrices();
		await openTwoDays();
		await press('Compact');

		const compact = ['Asset', 'Held', 'End price', 'Price change', 'Effect'];
		const expectCompact = () => {
			expect(headers()).toEqual(compact);
			const endPrice = within(rowOf(table('Prices'), 'VTI'))
				.getAllByRole('cell')
				.find((cell) => textOf(cell).includes('$317.43'));
			expect(endPrice).toHaveTextContent(/from \$310\.20/i);
		};
		expectCompact();
		await press('Zoom out');
		await settle();
		expectCompact();
		await choosePeriod('1 week');
		expectCompact();
		await press('Columns');
		expect(headers()).toEqual([
			'Asset',
			'Held',
			'Start price',
			'End price',
			'Price change',
			'Effect'
		]);
	});
});

describe('choosing what to ask', () => {
	const CHOICES = [
		['1 day', '2026-12-23'],
		['2 days', '2026-12-22'],
		['1 week', '2026-12-17'],
		['30 days', '2026-11-24'],
		['90 days', '2026-09-25'],
		['180 days', '2026-06-27'],
		['1 month', '2026-11-24'],
		['3 months', '2026-09-24'],
		['1 year', '2025-12-24']
	] as const;

	it.each(CHOICES)('uses the closing balances for %s', async (name, start) => {
		addTwoDays();
		changes.between(start, TODAY, from('40', '2.5', '42.5'));
		await openTwoDays();
		await choosePeriod(name);

		expect(askedChange()).toEqual({ from: start, to: TODAY });
		expect(periodField()).toHaveDisplayValue(name);
		expectAmount(said(), '+$2.50');
		if (name === '1 day') expect(said()).toMatch(/on Dec 24\b/);
		else expect(said()).toMatch(/(Jun|Sep|Nov|Dec) \d+.*Dec 24/);
	});

	it('offers fixed periods, calendar periods and Custom', async () => {
		addTwoDays();
		await openChanges();
		expect(optionsOf(periodField())).toEqual(
			expect.arrayContaining([...CHOICES.map(([name]) => name), 'Custom'])
		);
		expect(optionsOf(periodField())).toHaveLength(CHOICES.length + 1);
	});

	it('moves a fixed period with Ending', async () => {
		addTwoDays();
		changes.between('2026-12-08', '2026-12-10', from('70', '-0.5', '69.5'));
		await openTwoDays();
		await pickDay(field('Ending'), '2026-12-10');

		expect(askedChange()).toEqual({ from: '2026-12-08', to: '2026-12-10' });
		expect(periodField()).toHaveDisplayValue('2 days');
		expectAmount(said(), '−$0.50');
	});

	it.each([
		['30 days', '2026-10-31'],
		['1 month', '2026-10-30']
	])('keeps the meaning of %s after coincident dates separate', async (name, start) => {
		addTwoDays();
		await openTwoDays();
		await choosePeriod(name);
		expect(askedChange()).toEqual({ from: '2026-11-24', to: TODAY });

		await pickDay(field('Ending'), '2026-11-30');
		expect(askedChange()).toEqual({ from: start, to: '2026-11-30' });
		expect(periodField()).toHaveDisplayValue(name);
	});

	it('prefers a fixed duration for a link with just dates', async () => {
		addTwoDays();
		await open('/changes?since=2026-11-24&until=2026-12-24');
		await settle();
		expect(periodField()).toHaveDisplayValue('30 days');

		await pickDay(field('Ending'), '2026-12-23');
		expect(askedChange()).toEqual({ from: '2026-11-23', to: '2026-12-23' });
	});

	it.each([
		['2027-03-31', '1 month', '2027-02-28'],
		['2027-05-31', '3 months', '2027-02-28'],
		['2028-02-29', '1 year', '2027-02-28'],
		['2027-01-01', '1 day', '2026-12-31'],
		['2027-03-15', '2 days', '2027-03-13'], // over the change of the clocks
		['2026-11-02', '1 day', '2026-11-01']
	])('counts back from %s: %s', async (until, name, start) => {
		vi.setSystemTime(new Date('2028-06-15T16:00:00Z'));
		addTwoDays();
		await openTwoDays();
		await pickDay(field('Ending'), until);
		await choosePeriod(name);
		expect(askedChange()).toEqual({ from: start, to: until });
	});

	it('prefills both custom dates and stays in Custom while editing either one', async () => {
		addTwoDays();
		changes.between('2026-10-05', TODAY, from('30', '12', '42'));
		changes.between('2026-10-05', '2026-11-04', from('30', '10', '40'));
		await openTwoDays();
		const fromField = await customFrom();

		expect(fromField).toHaveValue(TWO_DAYS_AGO);
		expect(field('To')).toHaveValue(TODAY);
		expect(noField('Ending')).toBe(true);
		await pickDay(fromField, '2026-10-05');
		expect(askedChange()).toEqual({ from: '2026-10-05', to: TODAY });
		expectAmount(said(), '+$12.00');

		await pickDay(field('To'), '2026-11-04');
		expect(askedChange()).toEqual({ from: '2026-10-05', to: '2026-11-04' });
		expectAmount(said(), '+$10.00');
		expect(periodField()).toHaveDisplayValue('Custom');
		expect(field('From')).toHaveValue('2026-10-05');
	});

	it.each([
		{ what: 'on the same day', day: TODAY },
		{ what: 'after the end', day: '2026-12-25' }
	])('says that a period can not start $what, and goes on from there', async ({ day }) => {
		addTwoDays();
		changes.between('2026-12-20', TODAY, from('40', '2.5', '42.5'));
		await openTwoDays();
		await pickDay(await customFrom(), day);

		expect(askedChange()).toEqual({ from: TWO_DAYS_AGO, to: TODAY });
		const isRefused =
			screen.queryAllByRole('alert').length > 0 ||
			document.querySelector('[aria-invalid="true"]') !== null;
		expect(isRefused, 'it says what is wrong').toBe(true);

		await pickDay(field('From'), '2026-12-20');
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
		await openTwoDays();
		await choose(viewField(), 'Checking');
		await settle();

		expect(askedChange()).toEqual({ from: TWO_DAYS_AGO, to: TODAY, account: CHECKING });
		expect(viewField()).toHaveDisplayValue('Checking');
		expect(said()).toMatch(/−\$400\.00.{0,10}Dec 22\b/);
		for (const amount of ['$900.00', '$500.00']) expectAmount(said(), amount);
		expectAmount(inMoney('Savings'), '−$500.00');
		expectAmount(inMoney('Brokerage'), '+$100.00');
		expect(textOf(table('Money'))).not.toMatch(/Assets|Vanguard:/);

		await choosePeriod('1 week');
		expect(askedChange(), 'the account stays').toMatchObject({
			from: '2026-12-17',
			account: CHECKING
		});
		await choose(viewField(), 'Net worth');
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
			account: string | null = CHECKING
		): Promise<void> {
			addTwoDays();
			const reasons = parts.map(([kind, name, effect, who]) => because(kind, name, effect, [who]));
			const says = { ...from('100', '2400', '2500'), money: { total: '2400', reasons, split } };
			changes.between(TWO_DAYS_AGO, TODAY, says, account);
			await openTwoDays();
			if (account !== null) {
				await choose(viewField(), 'Checking');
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
			expect(said()).toContain(
				'Acme payroll was split between several places. All of its parts are listed, and together they add up to what it changed here.'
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
			expect(said()).toContain(
				'Acme payroll and Night School were split between several places. All of their parts are listed, and together they add up to what they changed here.'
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
		await openTwoDays();

		const [, ...names] = optionsOf(viewField());
		expect(new Set(names).size).toBe(names.length);
		await choose(
			viewField(),
			names.find((name) => name.includes('Chase'))!
		);
		await settle();
		expect(askedChange()).toMatchObject({ account: other.id });
	});

	it('keeps what was chosen in the address, for Back and for a link', async () => {
		addTwoDays();
		changes.between('2026-12-03', '2026-12-10', from('70', '-0.5', '69.5'), CHECKING);
		await openTwoDays();
		const start = address();
		await pickDay(field('Ending'), '2026-12-10');
		await choosePeriod('1 week');
		await choose(viewField(), 'Checking');
		await settle();
		const later = address();
		expect(later).not.toBe(start);

		await open(start);
		await settle();
		expect(periodField()).toHaveDisplayValue('2 days');
		expect(field('Ending')).toHaveValue(TODAY);
		expect(viewField()).toHaveDisplayValue('Net worth');
		expectAmount(said(), '+$346.07');

		await open(later);
		await settle();
		expect(askedChange()).toEqual({ from: '2026-12-03', to: '2026-12-10', account: CHECKING });
		expect(periodField()).toHaveDisplayValue('1 week');
		expect(field('Ending')).toHaveValue('2026-12-10');
		expect(viewField()).toHaveDisplayValue('Checking');
		expectAmount(said(), '−$0.50');
	});

	it('shows what was chosen last when an earlier answer takes longer', async () => {
		addTwoDays();
		changes.between('2026-12-17', TODAY, from('40', '2.5', '42.5'));
		changes.between('2026-11-24', TODAY, from('50', '3.75', '53.75'));
		await openTwoDays();
		const release = backend.hold('GET', /\/api\/changes\?.*from=2026-12-17/);
		await choose(periodField(), '1 week');
		await choose(periodField(), '1 month');
		await waitFor(() => expectAmount(said(), '+$3.75'));
		release();
		await settle();

		expectAmount(said(), '+$3.75');
		expect(said()).not.toContain('2.50');
		expect(periodField()).toHaveDisplayValue('1 month');
	});

	it('leaves the focus on the field where something was chosen', async () => {
		addTwoDays();
		await openTwoDays();
		await choosePeriod('1 week');
		expect(periodField()).toHaveFocus();
		await choose(viewField(), 'Checking');
		await settle();
		expect(viewField()).toHaveFocus();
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
		await openTwoDays();
		return listen();
	}

	it.each([
		{ what: 'a day', figure: '+$2.50', act: () => choosePeriod('1 week') },
		{ what: 'the last day', figure: '−$0.50', act: () => pickDay(field('Ending'), '2026-12-20') },
		{ what: 'an account', figure: '−$400.00', act: () => choose(viewField(), 'Checking') },
		{
			what: 'a day since which it is the same',
			figure: '+$346.07',
			act: () => choosePeriod('1 month')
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
		await choosePeriod('1 month');
		heard.length = 0;
		await choosePeriod('1 year');
		expectSaidOnce(heard, '+$346.07');
	});

	it('is only what was chosen last when someone was faster than the server', async () => {
		const heard = await openAndListen();
		const release = backend.hold('GET', /\/api\/changes\?.*from=2026-12-17/);
		await choose(periodField(), '1 week');
		await choose(periodField(), '1 month');
		release();
		await settle();
		expectSaidOnce(heard, '+$346.07');
		expect(heard.join()).not.toContain('2.50');
	});

	it('announces the new figure once after opening a day from the chart', async () => {
		addTwoDays();
		changes.between('2026-12-14', '2026-12-15', from('40', '1.25', '41.25'));
		await openChanges();
		const heard = listen();
		const line = drawing(/Net worth.*Nov 24.*Dec 24/);
		await follow(within(line).getByRole('link', { name: /^Dec 15,/ }));
		expect(document.activeElement).not.toBe(document.body);
		if (textOf(document.activeElement!).includes('+$1.25')) {
			expect(heard.join()).not.toContain('1.25');
		} else {
			expectSaidOnce(heard, '+$1.25');
		}
	});
});

describe('the day on the server', () => {
	// It's the 24th in the browser.
	it.each([
		{ where: 'ahead', day: '2026-12-25', before: '2026-11-25' },
		{ where: 'behind', day: '2026-12-23', before: '2026-11-23' }
	])('is what counts as today when it is $where', async ({ day, before }) => {
		addTwoDays();
		backend.serverDay = day;
		changes.between(before, day, from('70', '-0.5', '69.5'));
		await openChanges();

		expect(askedChange()).toEqual({ from: before, to: day });
		expect(periodField()).toHaveDisplayValue('30 days');
		expect(field('Ending')).toHaveValue(day);
		expectAmount(said(), '−$0.50');
	});
});

describe('getting there', () => {
	it('is in the navigation, as the page that is open', async () => {
		addTwoDays();
		await openTwoDays(true);
		const navigation = screen.getByRole('navigation', { name: 'Primary' });
		const link = within(navigation).getByRole('link', { name: 'What changed' });
		expect(link).toHaveAttribute('aria-current', 'page');
	});

	it('is next to the net worth on Accounts', async () => {
		addTwoDays();
		changes.between('2026-11-24', TODAY, from('10', '5', '15'));
		await open('/accounts');
		const [link, ...more] = screen
			.getAllByRole('link', { name: /what changed/i })
			.filter((one) => !one.closest('table'));
		expect(more).toEqual([]);
		await open(hrefOf(link!)!);
		await settle();

		expect(askedChange()).toEqual({ from: '2026-11-24', to: TODAY });
		expect(viewField()).toHaveDisplayValue('Net worth');
		expectAmount(said(), '+$5.00');
	});

	it.each([
		['Checking', CHECKING],
		['Brokerage', 'Assets:Vanguard:Brokerage']
	])('is on the page of an account: %s', async (name, id) => {
		addTwoDays();
		changes.between('2026-11-24', TODAY, from('70', '-0.5', '69.5'), id);
		await open(pathTo(id));
		const link = await screen.findByRole('link', { name: /what changed/i });
		await open(hrefOf(link)!);
		await settle();

		expect(askedChange()).toEqual({ from: '2026-11-24', to: TODAY, account: id });
		expect(viewField()).toHaveDisplayValue(name);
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
		await openTwoDays();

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
		await openTwoDays();
		expectAmount(said(), '+$346.07');
	});

	it('says why the change could not be loaded, shows no figures for it, and tries again', async () => {
		addTwoDays();
		const stop = backend.failAll('GET', /\/api\/changes\?/, 'The disk is full');
		await openTwoDays();
		await findAlert('The disk is full');

		expect(said()).not.toMatch(/\$0\.00|346\.07|nothing changed/i);
		expect(hasTable('Money')).toBe(false);
		expect(drawing(/Net worth.*Dec 22.*Dec 24/), 'the chart is there').toBeVisible();

		stop();
		await press('Try again');
		await waitFor(() => expectAmount(said(), '+$346.07'));
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('says what is wrong with the books', async () => {
		addTwoDays();
		backend.problem = 'hledger: Error: 2026.journal:12';
		await openTwoDays();
		await findAlert('2026.journal:12');
	});

	it('says so when an address is about an account that is gone', async () => {
		addTwoDays();
		await openTwoDays();
		await choose(viewField(), 'Savings');
		await settle();
		const link = address();
		await openTwoDays();
		backend.accounts = backend.accounts.filter((account) => account.name !== 'Savings');
		await open(link);
		await settle();

		await findAlert('There is no account called Assets:Ally Bank:Savings');
		expect(said()).not.toContain('346.07');
		// It's either the picker or a link that leads on from here.
		if (noField('View')) {
			const [path] = link.split('?');
			const onward = screen.getAllByRole('link').filter((one) => hrefOf(one) === path);
			expect(onward, 'a way on').toHaveLength(1);
			await open(path!);
		} else await choose(viewField(), 'Net worth');
		await settle();
		expectAmount(said(), '+$346.07');
		expectDrawable();
	});
});
