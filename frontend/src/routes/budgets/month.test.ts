import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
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
	showOutside,
	table,
	words
} from './testing/helpers';

const LINES = ['Rent', 'Groceries', 'Brokerage', 'Clothes'];

function expectFigures(budgeted: string, spent: string, remaining: string): void {
	expectAmount(figure('Budgeted'), budgeted);
	expectAmount(figure('Spent'), spent);
	expectAmount(figure('Remaining'), remaining);
}

const chart = () => screen.getByRole('slider', { name: 'Spending by day' });

describe('a month', () => {
	it('starts with the outside activity collapsed and no figures for an empty plan', async () => {
		addMonth();
		budget.addTarget('Income:Salary', '5000', DECEMBER);
		await openBudget();
		expect(screen.getByRole('heading', { level: 1, name: 'Budgets' })).toBeVisible();
		expect(document.body).toHaveTextContent('Nothing in your budget for December yet.');
		expect(screen.queryByRole('slider')).toBeNull();
		expect(screen.queryByRole('table')).toBeNull();
		expect(document.body).not.toHaveTextContent(/Salary|Money in|Money out|Left over|5,220/);
		const toggle = screen.getByRole('button', { name: /^Outside budget \(4\)/ });
		expect(toggle).toHaveAttribute('aria-expanded', 'false');
		expectAmount(textOf(toggle), '$2,360.00');
		await showOutside();
		expect(listed('Outside budget', LINES)).toEqual(LINES);
		for (const [name, id, amount] of [
			['Rent', 'Expenses:Rent', '$1,500.00'],
			['Groceries', 'Expenses:Groceries', '$480.00'],
			['Brokerage', BROKERAGE, '$400.00'],
			['Clothes', 'Expenses:Clothes', '−$20.00']
		] as const) {
			expectAmount(words(name), amount);
			expect(
				within(line(name)).getByRole('button', { name: `Include in budget for ${name}` })
			).toBeEnabled();
			expect(linksTo(budget.queryOf(id, DECEMBER), line(name)), name).not.toEqual([]);
		}
		expect(linksTo(budget.queryOf('Equity:Unexplained changes', DECEMBER))).toEqual([]);
	});

	it.each([
		['Groceries', '-600', '$600.00', '$480.00', '$120.00'],
		['Groceries', '-420', '$420.00', '$480.00', '−$60.00'],
		['Groceries', '0', '$0.00', '$480.00', '−$480.00'],
		['Clothes', '-100', '$100.00', '−$20.00', '$120.00'],
		['Travel', '-250.5', '$250.50', '$0.00', '$250.50']
	])('shows spending on %s with a rule for %s', async (name, target, plan, spent, remaining) => {
		addMonth();
		budget.addTarget(`Expenses:${name}`, target, '2026-10');
		await openBudget();
		expectFigures(plan, spent, remaining);
		expect(listed('In budget', [name])).toEqual([name]);
		await showOutside();
		expect(listed('Outside budget', [name])).toEqual([]);
		for (const amount of [plan, spent, remaining]) expectAmount(words(name), amount);
		expect(screen.queryByRole('alert')).toBeNull();
		expect(line(name).querySelector('[data-tone="error"], [data-tone="warning"]')).toBeNull();
	});

	it('uses the server’s remaining amounts even if they differ from the other two figures', async () => {
		addMonth();
		budget.addTarget('Expenses:Groceries', '-600', DECEMBER, { left: '7.25' });
		await openBudget();
		expectAmount(words('Groceries'), '−$7.25');
		expectAmount(figure('Remaining'), '−$7.25');
	});

	it('reads through the books’ day and lets the keyboard inspect only elapsed days', async () => {
		addMonth();
		backend.serverDay = '2026-12-23';
		budget.addTarget('Expenses:Rent', '-3100', DECEMBER);
		budget.daily.set(1, '0').set(2, '200');
		await openBudget();
		expect(document.body).toHaveTextContent(
			'Even pace spreads the full budget equally across 31 days.'
		);
		chart().focus();
		const expectDay = (day: number, spent: string, pace: string) => {
			const readout = chart().getAttribute('aria-valuetext')!;
			expect(readout).toContain(`Dec ${day}`);
			expectAmount(readout, spent);
			expectAmount(readout, pace);
			expect(readout).toMatch(/Spent.*Even pace/i);
			expect(textOutsideTables()).toContain(`Dec ${day}`);
			expectAmount(textOutsideTables(), pace);
		};
		expectDay(23, '$1,500.00', '$2,300.00');
		await fireEvent.keyDown(chart(), { key: 'Home' });
		expectDay(1, '$0.00', '$100.00');
		await fireEvent.keyDown(chart(), { key: 'ArrowRight' });
		expectDay(2, '$200.00', '$200.00');
		await fireEvent.keyDown(chart(), { key: 'ArrowLeft' });
		expectDay(1, '$0.00', '$100.00');
		await fireEvent.keyDown(chart(), { key: 'End' });
		await fireEvent.keyDown(chart(), { key: 'ArrowRight' });
		expectDay(23, '$1,500.00', '$2,300.00');
	});

	it('keeps the chart for a flat zero plan and hides Add when there is no other choice', async () => {
		backend.addDollar();
		backend.addAccount({ name: 'Checking', bank: 'Ally Bank' });
		budget.addTarget('Expenses:Travel', '0', DECEMBER);
		await openBudget();
		expectFigures('$0.00', '$0.00', '$0.00');
		expect(chart()).toBeVisible();
		expect(screen.queryByRole('button', { name: /Add to budget|Outside budget/ })).toBeNull();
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

		await showOutside();
		expectAmount(words('Food'), '$480.25');
		expect(words('Food')).toMatch(/119\.75/);
		const targets = textOf(table('In budget'));
		for (const part of ['Food itself', 'Snacks', 'Restaurants']) expect(targets).toContain(part);
		for (const amount of ['$10.25', '$300.00', '$170.00']) expectAmount(targets, amount);

		expectAmount(words('Home: Mortgage'), '$1,550.00');
		const others = textOf(table('Outside budget'));
		expect(others).toMatch(/Interest.*\$900\.00/);
		expect(others).toMatch(/Principal.*\$650\.00/);
		expect(others, 'only a loan has a principal').toMatch(/Later.*Brokerage.*\$400\.00/);
		expect(others).not.toMatch(/Snacks|Restaurants|Wells Fargo/);
		expect(
			screen.queryByRole('button', {
				name: /budget for (Snacks|Interest|Principal|Brokerage|Mortgage)$/
			})
		).toBeNull();
	});

	it('says what has no price, at its line and in the totals', async () => {
		addMonth();
		backend.addAsset('JPY', 'Japanese Yen');
		budget.spend(DECEMBER, { 'Expenses:Groceries': '-1000', 'Expenses:Trip': '-9000' }, 'JPY');
		budget.addTarget('Expenses:Trip', '-100', DECEMBER);
		budget.addTarget('Expenses:Groceries', '-600', DECEMBER);
		await openBudget();
		expectAmount(words('Groceries'), '$480.00');
		expect(words('Groceries')).toMatch(/Leaves out.*(JPY|Japanese Yen)/);
		expect(words('Trip')).toContain('No price');
		expect(words('Groceries')).not.toContain('$120.00');
		expect(figure('Spent')).toMatch(/Leaves out.*(JPY|Japanese Yen)/);
		expect(figure('Budgeted')).not.toContain('Leaves out');
		expect(screen.queryByRole('slider')).toBeNull();
		expect(textOutsideTables()).toMatch(/chart|spending by day/i);
		await showOutside();
		expect(words('Rent')).not.toMatch(/Leaves out|No price/);
	});

	it('keeps the chart when only outside activity lacks a price', async () => {
		addMonth();
		backend.addAsset('JPY', 'Japanese Yen');
		budget.spend(DECEMBER, { 'Expenses:Trip': '-9000' }, 'JPY');
		budget.addTarget('Expenses:Rent', '-1600', DECEMBER);
		await openBudget();
		expectFigures('$1,600.00', '$1,500.00', '$100.00');
		expect(chart()).toBeVisible();
		await showOutside();
		expect(words('Trip')).toContain('No price');
	});

	it('says how much is unexplained, and links to it', async () => {
		addMonth();
		budget.addTarget('Expenses:Groceries', '-500', DECEMBER);
		budget.spend(DECEMBER, { 'Equity:Unexplained changes': '-45.10' });
		await openBudget();

		expectFigures('$500.00', '$480.00', '$20.00');
		expect(textOutsideTables()).toContain('45.10');
		expect(linksTo(budget.queryOf('Equity:Unexplained changes', DECEMBER))).toHaveLength(1);
	});

	it.each([
		{ what: 'less', value: '-45.10' },
		{ what: 'more', value: '45.10' }
	])('says how much is not in its figures, and why that can be: $what', async ({ value }) => {
		addMonth();
		budget.addTarget('Expenses:Groceries', '-500', DECEMBER);
		budget.leaveOut(DECEMBER, value);
		await openBudget();

		expectFigures('$500.00', '$480.00', '$20.00');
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
		expect(words('Groceries')).toMatch(/120\.00/);
		expect(words('Groceries')).not.toContain('Only this month');
		const buttons = screen.getAllByRole('button', { name: /budget for/ });
		const names = buttons.map((button) => button.getAttribute('aria-label') ?? textOf(button));
		expect(names).toContain('Edit budget for Rent');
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
		await showOutside();
		expectAmount(words('Rent'), '$1,450.00');
		expect(listed('Outside budget', LINES)).toEqual(['Rent']);
		expect(listed('In budget', ['Travel'])).toEqual([]);

		await pick('This month');
		await screen.findByRole('heading', { level: 2, name: 'December 2026' });
		expectFigures('$250.00', '$0.00', '$250.00');
		expect(chart()).toBeVisible();

		await pick('Next month');
		await screen.findByRole('heading', { level: 2, name: 'January 2027' });
		expectFigures('$250.00', '$0.00', '$250.00');
		expect(screen.queryByRole('slider')).toBeNull();

		await openBudget('/budgets?month=2026-01', 'January 2026');
		await pick('Previous month');
		await screen.findByRole('heading', { level: 2, name: 'December 2025' });
	});

	it('is not an error when nothing happened', async () => {
		addMonth();
		await openBudget('/budgets?month=2026-03', 'March 2026');

		expect(document.body).toHaveTextContent('Nothing in your budget for March yet.');
		expect(screen.getByRole('button', { name: 'Add to budget' })).toBeEnabled();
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
		budget.addTarget('Expenses:Groceries', '-500', DECEMBER);
		await open(`/budgets?month=${month}`);
		await findAlert(`${month} is not a month`);
		await pick('This month');

		await screen.findByRole('heading', { level: 2, name: 'December 2026' });
		expectFigures('$500.00', '$480.00', '$20.00');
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
		await showOutside();
		await waitFor(() => expect(listed('Outside budget', LINES)).toEqual(LINES));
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
