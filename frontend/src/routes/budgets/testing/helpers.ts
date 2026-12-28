/** The month most tests start from, and how to find and do things on the budgets page. */

import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { expect } from 'vitest';
import {
	backend,
	budget,
	choose,
	field,
	hrefOf,
	open,
	press,
	settle,
	textOf,
	type
} from '../../accounts/testing/harness';

/** The month in which the tests run. */
export const DECEMBER = '2026-12';
export const BROKERAGE = 'Assets:Vanguard:Brokerage';

/** An everyday account and a brokerage, and what December brought and took. */
export function addMonth(): void {
	backend.addDollar();
	backend.addAccount({ name: 'Checking', bank: 'Ally Bank' });
	backend.addAccount({ name: 'Brokerage', bank: 'Vanguard', kind: 'investments' });
	budget.spend(DECEMBER, {
		'Expenses:Groceries': '-480',
		'Expenses:Rent': '-1500',
		'Expenses:Clothes': '20', // something returned
		'Income:Salary': '5200',
		[BROKERAGE]: '-400'
	});
}

/** Opens a month, and waits until it is shown. */
export async function openBudget(
	path = '/budgets',
	month = 'December 2026',
	withLayout = false
): Promise<void> {
	await open(path, withLayout);
	await screen.findByRole('heading', { level: 2, name: month });
}

export const table = (name: 'In budget' | 'Outside budget') => screen.getByRole('table', { name });

/** The row of a line, which starts with its name. "Food itself" is a part of Food. */
export function line(name: string): HTMLElement {
	const rows = screen
		.getAllByRole('row')
		.filter(
			(row) =>
				within(row).queryByRole('link', { name }) !== null ||
				(textOf(row).startsWith(name) && !/^([:\w]| itself)/.test(textOf(row).slice(name.length)))
		);
	expect(rows, `the row of ${name}`).toHaveLength(1);
	return rows[0]!;
}

export const words = (name: string) => textOf(line(name));

/** Which of these lines a table has, from top to bottom. */
export function listed(name: 'In budget' | 'Outside budget', lines: string[]): string[] {
	const found = screen.queryByRole('table', { name });
	if (!found) return [];
	return within(found)
		.getAllByRole('row')
		.flatMap((row) =>
			lines.filter(
				(one) => within(row).queryByRole('link', { name: one }) || textOf(row).startsWith(one)
			)
		);
}

/** What the page says above the chart, where "Spent" may also appear in the legend. */
export function figure(label: string): string {
	const names = screen.getAllByText(label).filter((element) => !element.closest('option, table'));
	expect(names.length, label).toBeGreaterThan(0);
	let element: HTMLElement | null = names[0]!;
	while (element && !/\d|No price/.test(textOf(element))) element = element.parentElement;
	return textOf(element!);
}

/** The links that open a search in Transactions. */
export const linksTo = (q: string, scope: HTMLElement = document.body) =>
	within(scope)
		.queryAllByRole('link')
		.filter((link) => {
			const { pathname, searchParams } = new URL(hrefOf(link) ?? '/', window.location.href);
			return pathname === '/transactions' && searchParams.get('q') === q;
		});

export const formCalled = (name: string) => screen.getByRole('form', { name });

/** Expands the outside section if needed. */
export async function showOutside(): Promise<void> {
	const toggle = await screen.findByRole('button', { name: /^Outside budget \(\d+\)/ });
	if (toggle.getAttribute('aria-expanded') !== 'true') await fireEvent.click(toggle);
	await screen.findByRole('table', { name: 'Outside budget' });
}

export async function openForm(button: string): Promise<HTMLElement> {
	if (button.startsWith('Include in budget')) await showOutside();
	await press(button);
	const found = await screen.findByRole('form', { name: button });
	await settle();
	return found;
}

/** Fills in a form for a target: how much, and "From December on" or "Only December". */
export async function fillIn(form: HTMLElement, amount: string, months: string): Promise<void> {
	await type(field('Budgeted', form), amount);
	await chooseMonths(form, months);
}

const optionIn = (form: HTMLElement, name: string) =>
	within(form).queryByRole<HTMLInputElement>('radio', { name }) ??
	within(form).getByRole<HTMLOptionElement>('option', { name });

export async function chooseMonths(form: HTMLElement, months: string): Promise<void> {
	const option = optionIn(form, months);
	if (option instanceof HTMLOptionElement) await choose(option.closest('select')!, months);
	else await fireEvent.click(option);
}

export function isChosen(form: HTMLElement, months: string): boolean {
	const option = optionIn(form, months);
	return option instanceof HTMLOptionElement ? option.selected : option.checked;
}

export async function formIsClosed(): Promise<void> {
	await waitFor(() => expect(screen.queryByRole('form')).toBeNull());
}
