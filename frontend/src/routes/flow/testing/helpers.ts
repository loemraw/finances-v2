/** The month most tests start from, and how to find and do things on "Cash flow". */

import { screen, within } from '@testing-library/svelte';
import { expect } from 'vitest';
import { backend, choose, field, flow, settle, textOf } from '../../accounts/testing/harness';
import { worth } from '../../changes/testing/fake-changes';
import { asked, drawing, openSection } from '../../changes/testing/helpers';
import { untilToday, type Flow, type Node } from './fake-flow';

export const openFlow = (withLayout = false) => openSection('Cash flow', withLayout);

/** With characters that an address has to encode. */
export const queryOf = (id: string) => `date:2026-12 any:"acct:^${id}(:|$)" & +`;

export function node(
	column: Node['column'],
	id: string,
	label: string,
	value: string,
	more: Partial<Node> = {}
): Node {
	return { id, label, value, column, query: queryOf(id), parts: [], ...more };
}

/** For what has no transactions of its own. */
export const plain = { query: null };

/** What December brought and took, all of which fits together. */
export const MONTH: Flow = {
	in: worth('5220'),
	out: worth('-3432.4'),
	left: worth('1787.6'),
	nodes: [
		node(0, 'Income:Salary', 'Salary', '5200'),
		node(0, 'Expenses:Food:Restaurants', 'Food: Restaurants', '20'),
		node(1, 'in', 'Money in', '5220', plain),
		node(2, 'Expenses:Home', 'Home', '2420'),
		node(2, 'Expenses:Food', 'Food', '612.4'),
		node(2, 'Assets:Vanguard:Brokerage', 'Brokerage', '400'),
		node(2, 'left', 'Left over', '1787.6', plain),
		node(3, 'Expenses:Home:Mortgage', 'Mortgage', '2420', {
			parts: [
				{ label: 'Interest', value: '1704.75', query: queryOf('Expenses:Home:Mortgage:Interest') },
				{ label: 'Principal', value: '715.25', query: queryOf('Liabilities:Mortgage') }
			]
		}),
		node(3, 'Expenses:Food:Groceries', 'Groceries', '602.15'),
		node(3, 'Expenses:Food itself', 'Food itself', '10.25')
	],
	links: [
		{ source: 'Income:Salary', target: 'in', value: '5200' },
		{ source: 'Expenses:Food:Restaurants', target: 'in', value: '20' },
		{ source: 'in', target: 'Expenses:Home', value: '2420' },
		{ source: 'in', target: 'Expenses:Food', value: '612.4' },
		{ source: 'in', target: 'Assets:Vanguard:Brokerage', value: '400' },
		{ source: 'in', target: 'left', value: '1787.6' },
		{ source: 'Expenses:Home', target: 'Expenses:Home:Mortgage', value: '2420' },
		{ source: 'Expenses:Food', target: 'Expenses:Food:Groceries', value: '602.15' },
		{ source: 'Expenses:Food', target: 'Expenses:Food itself', value: '10.25' }
	]
};

/** A month in which only groceries were bought, for this much. */
export const groceriesFor = (amount: string): Flow => ({
	in: worth('0'),
	out: worth(`-${amount}`),
	left: worth(`-${amount}`),
	nodes: [
		node(0, 'before', 'What was there', amount, plain),
		node(1, 'out', 'Money out', amount, plain),
		node(2, 'Expenses:Food', 'Food', amount),
		node(3, 'Expenses:Food:Groceries', 'Groceries', amount)
	],
	links: [
		{ source: 'before', target: 'out', value: amount },
		{ source: 'out', target: 'Expenses:Food', value: amount },
		{ source: 'Expenses:Food', target: 'Expenses:Food:Groceries', value: amount }
	]
});

export function addAccounts(): void {
	backend.addDollar();
	backend.addAccount({ name: 'Checking', bank: 'Ally Bank' });
	backend.addAccount({ name: 'Brokerage', bank: 'Vanguard', kind: 'investments' });
}

export function addMonth(): void {
	addAccounts();
	flow.between('2026-12-01', '2026-12-31', MONTH);
}

export const diagram = (when = 'December 2026') => drawing(`Cash flow in ${when}`);
export const table = () => screen.getByRole('table', { name: 'Where money came from and went' });
export const period = () => field('Period') as unknown as HTMLSelectElement;

/** The links in the diagram, by what they are called. */
export const nodesIn = (scope: HTMLElement) =>
	within(scope)
		.queryAllByRole('link')
		.map((link) => link.getAttribute('aria-label') ?? textOf(link));

/** The rows that start with a name, which "Food itself" doesn't for "Food". */
export function rows(name: string): string[] {
	return within(table())
		.getAllByRole('row')
		.map(textOf)
		.filter((text) => text.startsWith(name) && !/^([:\w]| itself)/.test(text.slice(name.length)));
}

/** The amounts in the row of a name, each with its sign. */
export function amountsAt(name: string): string[] {
	const [row, ...more] = rows(name);
	expect([row, more.length], `the row of ${name}`).toEqual([expect.any(String), 0]);
	return row!.match(/[+−]?\$[\d.,]+/g) ?? [];
}

/** The period that was last asked about. What is after today makes no difference. */
export function askedFlow(): { from?: string; to: string } {
	const last = asked('/api/flow');
	expect(last, 'what was asked for').toBeDefined();
	return { from: last!.from, to: untilToday(last!.to!) };
}

export async function choosePeriod(name: string): Promise<void> {
	await choose(period(), name);
	await settle();
}
