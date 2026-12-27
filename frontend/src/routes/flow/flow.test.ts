import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';
import {
	address,
	backend,
	choose,
	expectAmount,
	field,
	findAlert,
	flow,
	hrefOf,
	open,
	optionsOf,
	outline,
	pick,
	press,
	settle,
	textOf
} from '../accounts/testing/harness';
import { linksTo } from '../budgets/testing/helpers';
import { worth } from '../changes/testing/fake-changes';
import { expectDrawable, pickDay, said } from '../changes/testing/helpers';
import {
	addAccounts,
	addMonth,
	amountsAt,
	askedFlow,
	choosePeriod,
	diagram,
	groceriesFor,
	MONTH,
	node,
	nodesIn,
	openFlow,
	plain,
	period,
	queryOf,
	rows,
	table
} from './testing/helpers';

/** What the diagram links, with the sign that what went out has everywhere. */
const LINKED = [
	['Salary', '$5,200.00', 'Income:Salary'],
	['Food: Restaurants', '$20.00', 'Expenses:Food:Restaurants'],
	['Home', '−$2,420.00', 'Expenses:Home'],
	['Food', '−$612.40', 'Expenses:Food'],
	['Brokerage', '−$400.00', 'Assets:Vanguard:Brokerage'],
	['Mortgage', '−$2,420.00', 'Expenses:Home:Mortgage'],
	['Groceries', '−$602.15', 'Expenses:Food:Groceries'],
	['Food itself', '−$10.25', 'Expenses:Food itself']
] as const;

describe('where money came from and went', () => {
	it('starts with this month', async () => {
		addMonth();
		await openFlow();

		expect(screen.getByRole('heading', { level: 1, name: 'Cash flow' })).toBeVisible();
		expect(askedFlow()).toEqual({ from: '2026-12-01', to: '2026-12-24' });
		expect(period()).toHaveDisplayValue('Month');
		expect(diagram()).toBeVisible();
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('draws each place as a link to its transactions, with its amount', async () => {
		addMonth();
		await openFlow();

		expect(nodesIn(diagram()).sort()).toEqual(
			LINKED.map(([name, amount]) => `${name}, ${amount}`).sort()
		);
		for (const [name, amount, id] of LINKED) {
			const link = within(diagram()).getByRole('link', { name: `${name}, ${amount}` });
			expect(linksTo(queryOf(id), diagram()).includes(link), name).toBe(true);
		}
		expectDrawable();
	});

	it('shows what has no transactions of its own as text', async () => {
		addMonth();
		await openFlow();

		const words = textOf(diagram());
		for (const label of ['Money in', 'Left over']) expect(words).toContain(label);
		expect(words).toMatch(/Money in[,\s]*\$5,220\.00/);
		expect(words).toMatch(/Left over[,\s]*\$1,787\.60/);
		for (const link of screen.getAllByRole('link')) {
			expect(hrefOf(link)).not.toMatch(/null|undefined/);
		}
	});

	it('has all of it in the table too, with the same amounts and links', async () => {
		addMonth();
		await openFlow();

		for (const [name, amount, id] of LINKED) {
			expect(amountsAt(name), name).toEqual([amount]);
			expect(linksTo(queryOf(id), table()), name).not.toEqual([]);
		}
		expect(amountsAt('Money in')).toEqual(['$5,220.00']);
		expect(amountsAt('Left over')).toEqual(['$1,787.60']);
		expect(textOf(table())).not.toMatch(/null|undefined|NaN/);
	});

	it('lists what a category is made of only in the table, right under it', async () => {
		addMonth();
		await openFlow();

		expect(amountsAt('Interest')).toEqual(['−$1,704.75']);
		expect(amountsAt('Principal')).toEqual(['−$715.25']);
		for (const id of ['Expenses:Home:Mortgage:Interest', 'Liabilities:Mortgage']) {
			expect(linksTo(queryOf(id), table())).toHaveLength(1);
		}
		const names = outline(table(), ['Mortgage', 'Interest', 'Principal', 'Groceries']);
		expect(names.join()).toContain('Mortgage,Interest,Principal');
		expect(textOf(diagram())).not.toMatch(/Interest|Principal/);
	});

	it('says above it what came in, what went out and what is left', async () => {
		addMonth();
		await openFlow();
		for (const amount of ['$5,220.00', '−$3,432.40', '$1,787.60']) expectAmount(said(), amount);
	});

	it('lists categories below their group', async () => {
		addMonth();
		await openFlow();

		const order = within(table())
			.getAllByRole('row')
			.map((row) => textOf(row));
		const place = (name: string) =>
			order.findIndex(
				(text) => text.startsWith(name) && !/^([:\w]| itself)/.test(text.slice(name.length))
			);
		const groups = ['Home', 'Food', 'Brokerage'].map(place);
		const groupOf = (name: string) => Math.max(...groups.filter((group) => group < place(name)));
		expect(groupOf('Mortgage')).toBe(place('Home'));
		expect(groupOf('Groceries')).toBe(place('Food'));
		expect(groupOf('Food itself')).toBe(place('Food'));
	});

	it('takes every figure from the server, also when they do not fit together', async () => {
		addAccounts();
		flow.between('2026-12-01', '2026-12-31', {
			...{ in: worth('100'), out: worth('-77'), left: worth('5') },
			nodes: [
				node(0, 'Income:Salary', 'Salary', '61'),
				node(0, 'Income:Gifts', 'Gifts', '11'),
				node(1, 'in', 'Money in', '100', plain),
				node(2, 'Expenses:Food', 'Food', '43'),
				node(2, 'left', 'Left over', '5', plain),
				node(3, 'Expenses:Food:Groceries', 'Groceries', '20'),
				node(3, 'Expenses:Food:Snacks', 'Snacks', '7')
			],
			links: [
				{ source: 'Income:Salary', target: 'in', value: '60' },
				{ source: 'Income:Gifts', target: 'in', value: '12' },
				{ source: 'in', target: 'Expenses:Food', value: '44' },
				{ source: 'in', target: 'left', value: '6' },
				{ source: 'Expenses:Food', target: 'Expenses:Food:Groceries', value: '21' },
				{ source: 'Expenses:Food', target: 'Expenses:Food:Snacks', value: '8' }
			]
		});
		await openFlow();

		const expected = {
			Salary: '$61',
			Gifts: '$11',
			Food: '−$43',
			Groceries: '−$20',
			Snacks: '−$7'
		};
		for (const [name, amount] of Object.entries(expected)) {
			expect(nodesIn(diagram())).toContain(`${name}, ${amount}.00`);
			expect(amountsAt(name), name).toEqual([`${amount}.00`]);
		}
		expectAmount(textOf(diagram()), '$100.00');
		expect(amountsAt('Money in')).toEqual(['$100.00']);
		expect(amountsAt('Left over')).toEqual(['$5.00']);
		for (const amount of ['$100.00', '−$77.00', '$5.00']) expectAmount(said(), amount);
		// The two sources, the parts of Food, and what is left if one works it out.
		expect(textOf(table()) + said()).not.toMatch(/\$(72|27|29|23|28|57)\.00/);
	});

	it('is called "Money out" when more went out than came in', async () => {
		addAccounts();
		flow.between('2026-12-01', '2026-12-31', {
			...{ in: worth('300'), out: worth('-450'), left: worth('-150') },
			nodes: [
				node(0, 'Income:Salary', 'Salary', '300'),
				node(0, 'before', 'What was there', '150', plain),
				node(1, 'out', 'Money out', '450', plain),
				node(2, 'Expenses:Rent', 'Rent', '450')
			],
			links: [
				{ source: 'Income:Salary', target: 'out', value: '300' },
				{ source: 'before', target: 'out', value: '150' },
				{ source: 'out', target: 'Expenses:Rent', value: '450' }
			]
		});
		await openFlow();

		const words = textOf(diagram());
		expect(words).toContain('Money out');
		expect(words).toContain('What was there');
		expect(words).not.toMatch(/Money in|Left over/);
		expect(words).toMatch(/Money out[,\s]*−\$450\.00/);
		expect(words).toMatch(/What was there[,\s]*\$150\.00/);
		expect(amountsAt('What was there')).toEqual(['$150.00']);
		expect(amountsAt('Money out')).toEqual(['−$450.00']);
		expect(amountsAt('Rent')).toEqual(['−$450.00']);
		expect(textOf(table())).not.toContain('Left over');
		expectDrawable();
	});

	it('names what has no price', async () => {
		addMonth();
		backend.addAsset('JPY', 'Japanese Yen');
		flow.between('2026-12-01', '2026-12-31', {
			...MONTH,
			out: worth('-3432.4', ['JPY']),
			left: worth('1787.6', ['JPY'])
		});
		await openFlow();
		expect(said()).toMatch(/JPY|Japanese Yen/);
		expect(said()).toMatch(/no price/i);
	});

	it.each([
		['spent', 'out'],
		['earned', 'in']
	] as const)(
		'does not say that nothing happened when all that was %s has no price',
		async (_, way) => {
			addAccounts();
			backend.addAsset('JPY', 'Japanese Yen');
			const unknown = worth(null, ['JPY']);
			flow.between('2026-12-01', '2026-12-31', {
				...{ in: worth('0'), out: worth('0'), left: unknown, nodes: [], links: [] },
				[way]: unknown
			});
			await openFlow();

			expect(said()).toMatch(/JPY|Japanese Yen/);
			expect(said()).toMatch(/no price/i);
			expect(said()).not.toMatch(/no money|nothing|came in or went out/i);
			expect(document.body).not.toHaveTextContent(/null|undefined|NaN/);
			expect(screen.queryByRole('alert')).toBeNull();
		}
	);

	it('is no failure when nothing happened', async () => {
		addAccounts();
		await openFlow();

		expect(screen.queryByRole('alert')).toBeNull();
		expect(document.body).not.toHaveTextContent(/null|undefined|NaN/);
		expect(said()).toMatch(/\b(no|nothing)\b/i);
		expectDrawable();
		await pick('Previous');
		expect(askedFlow().from).toBe('2026-11-01');
	});
});

describe('choosing a period', () => {
	it.each([
		['Month', '2026-12-01', '2026-11-01', '2026-11-30'],
		['Quarter', '2026-10-01', '2026-07-01', '2026-09-30'],
		['Year', '2026-01-01', '2025-01-01', '2025-12-31']
	])('goes back and forth by a %s', async (name, start, before, end) => {
		addAccounts();
		flow.between(start, '2026-12-31', MONTH);
		flow.between(before, end, groceriesFor('33.5'));
		await openFlow();
		await choosePeriod('Year');
		await choosePeriod(name);
		expect(askedFlow()).toEqual({ from: start, to: '2026-12-24' });
		expect(rows('Salary')).toHaveLength(1);

		await pick('Previous');
		expect(askedFlow()).toEqual({ from: before, to: end });
		expect(period()).toHaveDisplayValue(name);
		expect(amountsAt('Food')).toEqual(['−$33.50']);
		expect(rows('Salary')).toEqual([]);

		await pick('Next');
		expect(askedFlow()).toEqual({ from: start, to: '2026-12-24' });
		expect(rows('Salary')).toHaveLength(1);
	});

	it('offers these and other days', async () => {
		addMonth();
		await openFlow();
		expect(optionsOf(period())).toEqual(['Month', 'Quarter', 'Year', 'Other days…']);
	});

	it('names the diagram after its month', async () => {
		addMonth();
		flow.between('2026-11-01', '2026-11-30', groceriesFor('33.5'));
		await openFlow();
		await pick('Previous');
		expect(nodesIn(diagram('November 2026'))).toContain('Food, −$33.50');
	});

	it('knows how long February is, and what comes after December', async () => {
		vi.setSystemTime(new Date('2028-03-31T16:00:00Z'));
		addAccounts();
		await openFlow();
		await pick('Previous');
		expect(askedFlow()).toEqual({ from: '2028-02-01', to: '2028-02-29' });
		await pick('Previous');
		await pick('Previous');
		expect(askedFlow()).toEqual({ from: '2027-12-01', to: '2027-12-31' });
		await pick('Next');
		expect(askedFlow()).toEqual({ from: '2028-01-01', to: '2028-01-31' });
	});

	it('takes any two days', async () => {
		addMonth();
		flow.between('2026-11-10', '2026-12-05', groceriesFor('33.5'));
		await openFlow();
		await choosePeriod('Other days…');
		await pickDay(field('From'), '2026-11-10');
		await pickDay(field('To'), '2026-12-05');

		expect(askedFlow()).toEqual({ from: '2026-11-10', to: '2026-12-05' });
		expect(amountsAt('Food')).toEqual(['−$33.50']);
		expect(period()).toHaveDisplayValue('Other days…');
	});

	it('says so when the days are the wrong way around, and goes on from there', async () => {
		addMonth();
		flow.between('2026-11-10', '2026-12-05', groceriesFor('33.5'));
		await openFlow();
		await choosePeriod('Other days…');
		await pickDay(field('To'), '2026-12-05');
		await pickDay(field('From'), '2026-12-10');
		const isRefused =
			screen.queryAllByRole('alert').length > 0 ||
			document.querySelector('[aria-invalid="true"]') !== null;
		expect(isRefused, 'it says what is wrong').toBe(true);

		await pickDay(field('From'), '2026-11-10');
		expect(amountsAt('Food')).toEqual(['−$33.50']);
		expect(screen.queryByRole('alert')).toBeNull();
		expect(document.querySelector('[aria-invalid="true"]')).toBeNull();
	});

	it('keeps what was chosen in the address, for Back and for a link', async () => {
		addMonth();
		flow.between('2026-07-01', '2026-09-30', groceriesFor('33.5'));
		await openFlow();
		const start = address();
		await choosePeriod('Quarter');
		await pick('Previous');
		const later = address();

		await open(start);
		await settle();
		expect(period()).toHaveDisplayValue('Month');
		expect(rows('Salary')).toHaveLength(1);

		await open(later);
		await settle();
		expect(period()).toHaveDisplayValue('Quarter');
		expect(askedFlow()).toEqual({ from: '2026-07-01', to: '2026-09-30' });
		expect(amountsAt('Food')).toEqual(['−$33.50']);
	});

	it('shows what was chosen last when an earlier answer takes longer', async () => {
		addMonth();
		flow.between('2026-10-01', '2026-12-31', groceriesFor('33.5'));
		flow.between('2026-01-01', '2026-12-31', groceriesFor('44.5'));
		await openFlow();
		const release = backend.hold('GET', /\/api\/flow\?.*from=2026-10-01/);
		await choose(period(), 'Quarter');
		await choose(period(), 'Year');
		await waitFor(() => expect(amountsAt('Food')).toEqual(['−$44.50']));
		release();
		await settle();
		expect(amountsAt('Food')).toEqual(['−$44.50']);
		expect(period()).toHaveDisplayValue('Year');
	});

	it('leaves the focus where it was', async () => {
		addMonth();
		await openFlow();
		await choosePeriod('Quarter');
		expect(period()).toHaveFocus();
	});
});

describe('what it needs', () => {
	it.each([
		{ what: 'a main asset', arrange: () => (backend.main = null), says: /main asset/i },
		{
			what: 'an everyday account',
			arrange: () => (backend.accountCalled('Checking')!.everyday = false),
			says: /everyday account/i
		}
	])('is $what, and it links to where to get it', async ({ arrange, says }) => {
		addMonth();
		arrange();
		await openFlow();

		expect(screen.getByRole('heading', { level: 1, name: 'Cash flow' })).toBeVisible();
		expect(document.body).toHaveTextContent(says);
		const links = screen.getAllByRole('link').map((link) => hrefOf(link) ?? '');
		expect(links.some((href) => /^\/accounts\b/.test(href))).toBe(true);
		expect(screen.queryByRole('button', { name: 'Try again' }), 'it is no failure').toBeNull();
		expect(document.body).not.toHaveTextContent('$0.00');
	});

	it('is in the navigation, as the page that is open', async () => {
		addMonth();
		await openFlow(true);
		const navigation = screen.getByRole('navigation', { name: 'Primary' });
		const link = within(navigation).getByRole('link', { name: 'Cash flow' });
		expect(link).toHaveAttribute('aria-current', 'page');
	});

	it('says why it could not be loaded, without an empty diagram, and tries again', async () => {
		addMonth();
		const stop = backend.failAll('GET', /\/api\/flow/, 'The disk is full');
		await openFlow();
		await findAlert('The disk is full');
		expect(screen.queryByRole('table')).toBeNull();
		expect(document.body).not.toHaveTextContent('$0.00');

		stop();
		await press('Try again');
		await waitFor(() => expect(rows('Salary')).toHaveLength(1));
		expect(screen.queryByRole('alert')).toBeNull();
	});
});
