import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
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
	listen,
	open,
	optionsOf,
	outline,
	pick,
	press,
	room,
	settle,
	textOf
} from '../accounts/testing/harness';
import { linksTo } from '../budgets/testing/helpers';
import { worth } from '../changes/testing/fake-changes';
import { expectDrawable, expectSaidOnce, pickDay, said } from '../changes/testing/helpers';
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

	it.each([1000, 760])(
		'shortens a name that has no room, but never leaves out an amount, %s wide',
		async (width) => {
			room.width = width;
			addAccounts();
			const long = (what: string) => `${what} with a name that nobody has the room for`;
			const [job, fund, treats] = [long('Work'), long('Brokerage'), long('Treats')];
			flow.between('2026-12-01', '2026-12-31', {
				...{ in: worth('1000'), out: worth('-512.4'), left: worth('487.6') },
				nodes: [
					node(0, 'Income:Work', job, '1000'),
					node(1, 'in', 'Money in', '1000', plain),
					node(2, 'Expenses:Food', 'Food', '212.4'),
					node(2, 'Assets:Fund', fund, '300'),
					node(2, 'left', 'Left over', '487.6', plain),
					node(3, 'Expenses:Food:Treats', treats, '212.4')
				],
				links: [
					{ source: 'Income:Work', target: 'in', value: '1000' },
					{ source: 'in', target: 'Expenses:Food', value: '212.4' },
					{ source: 'in', target: 'Assets:Fund', value: '300' },
					{ source: 'in', target: 'left', value: '487.6' },
					{ source: 'Expenses:Food', target: 'Expenses:Food:Treats', value: '212.4' }
				]
			});
			await openFlow();

			for (const [name, amount] of [
				[job, '$1,000.00'],
				[fund, '−$300.00'],
				[treats, '−$212.40']
			] as const) {
				const link = within(diagram()).getByRole('link', { name: `${name}, ${amount}` });
				const drawn = link.cloneNode(true) as HTMLElement;
				for (const title of drawn.querySelectorAll('title')) title.remove();
				const [, start = ''] = /^(.*\S)\s*…/.exec(textOf(drawn)) ?? [];
				expect(start.length, `"${textOf(drawn)}" is the start of the name`).toBeGreaterThan(2);
				expect(name.startsWith(start), `"${start}" starts "${name}"`).toBe(true);
				expect(textOf(drawn)).toMatch(/… ?\S+$/);
				expectAmount(textOf(drawn), amount);

				await fireEvent.pointerEnter(link);
				expect(textOf(diagram()) + said(), 'all of it when pointing at it').toContain(name);
				await fireEvent.pointerLeave(link);
			}
			for (const amount of ['$1,000.00', '−$212.40', '$487.60']) {
				expectAmount(textOf(diagram()), amount);
			}
		}
	);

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

	const FROM = ['From', '2026-11-10'] as const;
	const TO = ['To', '2026-12-05'] as const;

	it.each([
		{ first: FROM, then: TO },
		{ first: TO, then: FROM }
	])('keeps $first.0 while the server is slow, and $then.0 counts too', async ({ first, then }) => {
		addMonth();
		flow.between('2026-11-10', '2026-12-05', groceriesFor('33.5'));
		await openFlow();
		await choosePeriod('Other days…');
		const release = backend.hold('GET', /\/api\/flow\?/);
		const expectKept = (...fields: (typeof FROM | typeof TO)[]) => {
			for (const [name, day] of fields) expect(field(name), name).toHaveValue(day);
		};

		await pickDay(field(first[0]), first[1]);
		expectKept(first);
		await pickDay(field(then[0]), then[1]);
		expectKept(first, then);
		release();
		await settle();
		expectKept(first, then);
		expect(askedFlow()).toEqual({ from: '2026-11-10', to: '2026-12-05' });
		expect(amountsAt('Food')).toEqual(['−$33.50']);
		expect(period()).toHaveDisplayValue('Other days…');
	});

	it('keeps a From that is after To, until To is chosen as well', async () => {
		addMonth();
		flow.between('2026-11-01', '2026-11-10', groceriesFor('44.5'));
		flow.between('2026-12-05', '2026-12-20', groceriesFor('33.5'));
		await openFlow();
		await choosePeriod('Other days…');
		await pickDay(field('From'), '2026-11-01');
		await pickDay(field('To'), '2026-11-10');
		await pickDay(field('From'), '2026-12-05');
		expect(field('From')).toHaveValue('2026-12-05');

		await pickDay(field('To'), '2026-12-20');
		expect(askedFlow()).toEqual({ from: '2026-12-05', to: '2026-12-20' });
		expect(amountsAt('Food')).toEqual(['−$33.50']);
		expect(document.querySelector('[aria-invalid="true"]')).toBeNull();
	});

	it('forgets the days once another kind of period is chosen meanwhile', async () => {
		addMonth();
		await openFlow();
		await choosePeriod('Other days…');
		const release = backend.hold('GET', /\/api\/flow\?.*from=2026-11-10/);
		await pickDay(field('From'), '2026-11-10');
		await choosePeriod('Month');
		release();
		await settle();
		expect(period()).toHaveDisplayValue('Month');
		expect(rows('Salary')).toHaveLength(1);
		await choosePeriod('Other days…');
		expect(field('From')).toHaveValue('2026-12-01');
	});

	it.each([
		{ what: 'a quarter', act: () => choosePeriod('Quarter') },
		{ what: 'a day', act: () => pickDay(field('From'), '2026-11-10') }
	])('has a screen reader say the new figure once after choosing $what', async ({ what, act }) => {
		addMonth();
		flow.between('2026-10-01', '2026-12-31', groceriesFor('33.5'));
		flow.between('2026-11-10', '2026-12-31', groceriesFor('33.5'));
		await openFlow();
		if (what === 'a day') await choosePeriod('Other days…');
		const heard = listen();
		await act();
		expect(amountsAt('Food')).toEqual(['−$33.50']);
		expectSaidOnce(heard, '−$33.50');
	});

	it.each(['Month', 'Other days…'])('gives no two things the same name: %s', async (kind) => {
		addMonth();
		await openFlow();
		await choosePeriod('Year');
		flow.between('2026-01-01', '2026-12-31', MONTH);
		await choosePeriod(kind);

		const names: string[] = [];
		const roles = ['navigation', 'region', 'group', 'img', 'figure', 'table', 'heading'];
		for (const role of [...roles, 'combobox', 'button', 'link']) {
			screen.queryAllByRole(role, {
				name: (name, element) => {
					// A heading may be what something else is named after.
					const isItsOwn =
						!element.id || !document.querySelector(`[aria-labelledby~="${element.id}"]`);
					if (isItsOwn) names.push(name);
					return false;
				}
			});
		}
		for (const day of ['From', 'To'])
			if (kind !== 'Month') names.push(textOf(field(day).labels![0]!));
		expect(names).toContain('Period');
		expect(names).toContain('Earlier or later');
		expect(names).toContain('Previous');
		expect(names).not.toContain('');
		expect(names.filter((name, index) => names.indexOf(name) !== index)).toEqual([]);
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
