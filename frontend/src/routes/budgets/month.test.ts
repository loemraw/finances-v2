import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	budget,
	expectAmount,
	findAlert,
	hrefOf,
	lineAround,
	open,
	pick,
	press,
	settle,
	textOf,
	textOutsideTables
} from '../accounts/testing/harness';
import { click } from '../transactions/testing/helpers';
import {
	addMonth,
	BROKERAGE,
	DECEMBER,
	figure,
	line,
	linksTo,
	listed,
	openBudget,
	table,
	words
} from './testing/helpers';

const LINES = ['Rent', 'Groceries', 'Brokerage', 'Salary', 'Clothes'];

function expectFigures(moneyIn: string, moneyOut: string, leftOver: string): void {
	expectAmount(figure('Money in'), moneyIn);
	expectAmount(figure('Money out'), moneyOut);
	expectAmount(figure('Left over'), leftOver);
}

describe('a month', () => {
	it('says what came in, what went out and where, with its sign', async () => {
		addMonth();
		await openBudget();

		expect(screen.getByRole('heading', { level: 1, name: 'Budgets' })).toBeVisible();
		expectFigures('$5,220.00', '−$2,380.00', '$2,840.00');
		expect(listed('Everything else', LINES)).toEqual(LINES);
		expect(listed('Targets', LINES)).toEqual([]);
		for (const [name, id, amount] of [
			['Rent', 'Expenses:Rent', '−$1,500.00'],
			['Groceries', 'Expenses:Groceries', '−$480.00'],
			['Brokerage', BROKERAGE, '−$400.00'],
			['Salary', 'Income:Salary', '$5,200.00'],
			['Clothes', 'Expenses:Clothes', '$20.00']
		] as const) {
			expectAmount(words(name), amount);
			const set = within(line(name)).getByRole('button', { name: `Set a target for ${name}` });
			expect(set).toBeEnabled();
			expect(linksTo(budget.queryOf(id, DECEMBER), line(name)), name).not.toEqual([]);
		}
		expect(linksTo(budget.queryOf('Equity:Unexplained changes', DECEMBER))).toEqual([]);
	});

	it.each([
		['Groceries', 'Expenses:Groceries', '-600', '120.00 left', '−$480.00', '−$600.00'],
		['Groceries', 'Expenses:Groceries', '-420', '60.00 over', '−$480.00', '−$420.00'],
		['Groceries', 'Expenses:Groceries', '0', '480.00 over', '−$480.00', '$0.00'],
		['Clothes', 'Expenses:Clothes', '-100', '120.00 left', '$20.00', '−$100.00'],
		['Travel', 'Expenses:Travel', '-250.5', '250.50 left', '$0.00', '−$250.50'],
		['Salary', 'Income:Salary', '6200', '1,000.00 to come', '$5,200.00', '$6,200.00'],
		['Salary', 'Income:Salary', '5000', '200.00 extra', '$5,200.00', '$5,000.00'],
		['Bonus', 'Income:Bonus', '800', '800.00 to come', '$0.00', '$800.00']
	])(
		'says for %s (%s) with a target of %s: "%s"',
		async (name, id, target, says, actual, shown) => {
			addMonth();
			budget.addTarget(id, target, '2026-10');
			await openBudget();

			expect(listed('Targets', [name])).toEqual([name]);
			expect(listed('Everything else', [name])).toEqual([]);
			expectAmount(words(name), actual);
			expectAmount(words(name), shown);
			const [, amount, what] = /^(\S+) (.*)$/.exec(says)!;
			const said = [...words(name).matchAll(/(\S+) (left|over|to come|extra)\b/g)];
			expect(said.map(([, much, how]) => [much!.replace('$', ''), how])).toEqual([[amount, what]]);
			// Going over is no failure.
			expect(screen.queryByRole('alert')).toBeNull();
			expect(line(name).querySelector('[data-tone="error"], [data-tone="warning"]')).toBeNull();
		}
	);

	it.each([
		['Groceries', 'Expenses:Groceries', '-7.25', /7\.25 left/],
		['Groceries', 'Expenses:Groceries', '7.25', /7\.25 over/],
		['Salary', 'Income:Salary', '-7.25', /7\.25 extra/]
	])('takes what is left from the server: %s (%s), %s', async (name, id, left, says) => {
		addMonth();
		// It doesn't fit the other two figures, so a page that works it out says something else.
		budget.addTarget(id, id.startsWith('Income') ? '6200' : '-600', DECEMBER, { left });
		await openBudget();

		expect(words(name)).toMatch(says);
		expect(words(name).match(/left|over|to come|extra/g)).toHaveLength(1);
	});

	it('lists what a line sums up underneath it', async () => {
		addMonth();
		backend.addAccount({
			...{ name: 'Mortgage', bank: 'Wells Fargo', kind: 'loan' },
			budget_under: 'Expenses:Home:Mortgage'
		});
		backend.accountCalled('Brokerage')!.budget_under = 'Expenses:Later';
		budget.spend(DECEMBER, {
			'Expenses:Food': '-10.25',
			'Expenses:Food:Snacks': '-300',
			'Expenses:Food:Restaurants': '-170',
			'Expenses:Home:Mortgage:Interest': '-900',
			'Liabilities:Wells Fargo:Mortgage': '-650'
		});
		budget.addTarget('Expenses:Food', '-600', '2026-12');
		await openBudget();

		expectAmount(words('Food'), '−$480.25');
		expect(words('Food')).toMatch(/119\.75 left/);
		const targets = textOf(table('Targets'));
		for (const part of ['Food itself', 'Snacks', 'Restaurants']) expect(targets).toContain(part);
		for (const amount of ['−$10.25', '−$300.00', '−$170.00']) expectAmount(targets, amount);

		expectAmount(words('Home: Mortgage'), '−$1,550.00');
		const others = textOf(table('Everything else'));
		expect(others).toMatch(/Interest.*−\$900\.00/);
		expect(others).toMatch(/Principal.*−\$650\.00/);
		expect(others, 'only a loan has a principal').toMatch(/Later.*Brokerage.*−\$400\.00/);
		expect(others).not.toMatch(/Snacks|Restaurants|Wells Fargo/);
		expect(
			screen.queryByRole('button', {
				name: /target for (Snacks|Interest|Principal|Brokerage|Mortgage)$/
			})
		).toBeNull();
	});

	it('says what has no price, at its line and in the totals', async () => {
		addMonth();
		backend.addAsset('JPY', 'Japanese Yen');
		budget.spend(DECEMBER, { 'Expenses:Groceries': '-1000', 'Expenses:Trip': '-9000' }, 'JPY');
		budget.addTarget('Expenses:Trip', '-100', DECEMBER);
		await openBudget();

		expectAmount(words('Groceries'), '−$480.00');
		expect(words('Groceries')).toMatch(/Leaves out.*(JPY|Japanese Yen)/);
		expect(words('Trip')).toContain('No price');
		expect(words('Trip'), 'nobody knows what is left').not.toMatch(/\d (left|over)/);
		expect(words('Rent')).not.toMatch(/Leaves out|No price/);
		for (const label of ['Money out', 'Left over']) {
			expect(figure(label)).toMatch(/Leaves out.*(JPY|Japanese Yen)/);
		}
		expect(figure('Money in')).not.toContain('Leaves out');
	});

	it('says how much is unexplained, and links to it', async () => {
		addMonth();
		budget.spend(DECEMBER, { 'Equity:Unexplained changes': '-45.10' });
		await openBudget();

		expectFigures('$5,220.00', '−$2,380.00', '$2,840.00');
		expect(textOutsideTables()).toContain('45.10');
		expect(linksTo(budget.queryOf('Equity:Unexplained changes', DECEMBER))).toHaveLength(1);
	});

	it.each([
		{ what: 'less', value: '-45.10' },
		{ what: 'more', value: '45.10' }
	])('says how much is not in its figures, and why that can be: $what', async ({ value }) => {
		addMonth();
		budget.leaveOut(DECEMBER, value);
		await openBudget();

		expectFigures('$5,220.00', '−$2,380.00', '$2,840.00');
		const said = lineAround(screen.getByText(/by hand/i), '45.10');
		expectAmount(said.replace(/[−-](?=\$)/g, ''), '$45.10');
		expect(screen.queryByRole('alert'), 'it is no failure').toBeNull();

		await pick('Previous month');
		await screen.findByRole('heading', { level: 2, name: 'November 2026' });
		expect(textOutsideTables(), 'only in the month it is about').not.toMatch(/by hand|45\.10/i);
	});

	it('says that something is not in its figures also when its price is missing', async () => {
		addMonth();
		backend.addAsset('EUR', 'Euro');
		budget.leaveOut(DECEMBER, null, ['EUR']);
		await openBudget();

		expect(lineAround(screen.getByText(/by hand/i), 'Euro')).not.toMatch(/null|\$0/);
	});

	it('says nothing about that in ordinary books', async () => {
		addMonth();
		await openBudget();

		expect(textOutsideTables()).not.toMatch(/by hand/i);
	});

	it('marks a target for one month, and leaves one written by hand alone', async () => {
		addMonth();
		budget.addTarget('Expenses:Rent', '-1500', DECEMBER, { only_month: true });
		budget.addTarget('Expenses:Groceries', '-600', '2026-10', { by_hand: true });
		await openBudget();

		expect(words('Rent')).toContain('Only this month');
		expect(words('Rent')).not.toContain('budget.journal');
		expect(words('Groceries')).toContain('Set in budget.journal');
		expect(words('Groceries')).toMatch(/120\.00 left/);
		expect(words('Groceries')).not.toContain('Only this month');
		const buttons = screen.getAllByRole('button', { name: /target for/ });
		const names = buttons.map((button) => button.getAttribute('aria-label') ?? textOf(button));
		expect(names).toContain('Change target for Rent');
		expect(names.join()).not.toContain('Groceries');
	});
});

describe('going through the months', () => {
	it('shows each with its own figures, and goes back to this one', async () => {
		addMonth();
		budget.spend('2026-11', { 'Expenses:Rent': '-1450' });
		budget.addTarget('Expenses:Travel', '-250', DECEMBER);
		await openBudget();

		await pick('Previous month');
		await screen.findByRole('heading', { level: 2, name: 'November 2026' });
		expectFigures('$0.00', '−$1,450.00', '−$1,450.00');
		expect(listed('Everything else', LINES)).toEqual(['Rent']);
		expect(listed('Targets', ['Travel'])).toEqual([]);

		await pick('This month');
		await screen.findByRole('heading', { level: 2, name: 'December 2026' });
		expectAmount(figure('Money in'), '$5,220.00');

		await pick('Next month');
		await screen.findByRole('heading', { level: 2, name: 'January 2027' });
		expect(words('Travel')).toMatch(/250\.00 left/);

		await openBudget('/budgets?month=2026-01', 'January 2026');
		await pick('Previous month');
		await screen.findByRole('heading', { level: 2, name: 'December 2025' });
	});

	it('is not an error when nothing happened', async () => {
		addMonth();
		await openBudget('/budgets?month=2026-03', 'March 2026');

		expectFigures('$0.00', '$0.00', '$0.00');
		expect(screen.getByRole('button', { name: 'Add a target' })).toBeEnabled();
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('keeps the focus on the page after "This month", which is gone then', async () => {
		addMonth();
		await openBudget('/budgets?month=2026-11', 'November 2026');
		await pick('This month');
		await screen.findByRole('heading', { level: 2, name: 'December 2026' });

		expect(screen.queryByRole('link', { name: 'This month' })).toBeNull();
		expect(document.activeElement).not.toBe(document.body);
	});

	it('keeps the focus on the page after "Try again" loads the month', async () => {
		addMonth();
		const stop = backend.failAll('GET', /\/budget/, 'The disk is full');
		await open('/budgets');
		await findAlert('The disk is full');
		stop();
		await click(screen.getByRole('button', { name: 'Try again' }));
		await screen.findByRole('heading', { level: 2, name: 'December 2026' });
		await settle();

		expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
		expect(document.activeElement).not.toBe(document.body);
	});

	it.each(['2026-13', 'December'])('offers this month instead of %s', async (month) => {
		addMonth();
		await open(`/budgets?month=${month}`);
		await findAlert(`${month} is not a month`);
		await pick('This month');

		await screen.findByRole('heading', { level: 2, name: 'December 2026' });
		expectFigures('$5,220.00', '−$2,380.00', '$2,840.00');
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('does not show a month that it could not read as an empty one', async () => {
		addMonth();
		await open('/budgets?month=2026-13');
		await findAlert('2026-13 is not a month');
		expect(document.body).not.toHaveTextContent('$0.00');

		const stop = backend.failAll('GET', /\/budget/, 'The disk is full');
		await open('/budgets');
		await findAlert('The disk is full');
		expect(document.body).not.toHaveTextContent('$0.00');
		stop();
		await press('Try again');
		await waitFor(() => expect(listed('Everything else', LINES)).toEqual(LINES));
		expect(screen.queryByRole('alert')).toBeNull();
	});
});

describe('what a budget needs', () => {
	const leadsToAccounts = () =>
		screen.getAllByRole('link').some((link) => /^\/accounts\b/.test(hrefOf(link) ?? ''));

	it.each([
		{
			what: 'a main asset',
			arrange: () => (backend.main = null),
			says: /main asset/i
		},
		{
			what: 'an everyday account',
			arrange: () => (backend.accountCalled('Checking')!.everyday = false),
			says: /everyday account/i
		}
	])('is $what, and it links to where to get it', async ({ arrange, says }) => {
		addMonth();
		arrange();
		await open('/budgets');
		await settle();

		expect(screen.getByRole('heading', { level: 1, name: 'Budgets' })).toBeVisible();
		expect(document.body).toHaveTextContent(says);
		expect(leadsToAccounts()).toBe(true);
		expect(screen.queryByRole('button', { name: 'Try again' }), 'it is no failure').toBeNull();
	});
});
