/** The two days most tests start from, and how to find and do things on "What changed". */

import { fireEvent, screen, within } from '@testing-library/svelte';
import { expect } from 'vitest';
import {
	backend,
	changes,
	choose,
	close,
	countAmount,
	field,
	hrefOf,
	open,
	settle,
	textOf,
	transactions,
	type
} from '../../accounts/testing/harness';
import { worth, type Change, type PriceReason, type Reason } from './fake-changes';

export const CHECKING = 'Assets:Ally Bank:Checking';
export const VANGUARD = 'Assets:Vanguard:Brokerage';
export const TODAY = '2026-12-24';
/** The start of the explicit two-day fixture. */
export const TWO_DAYS_AGO = '2026-12-22';

/** Where the navigation leads for each page. */
const addresses = new Map<string, string>();

/** Opens a page by its name in the navigation, and waits for all that it asks for. */
export async function openSection(
	name: string,
	withLayout = false,
	search?: URLSearchParams
): Promise<void> {
	if (!addresses.has(name)) {
		await open('/accounts', true);
		const navigation = screen.getByRole('navigation', { name: 'Primary' });
		addresses.set(name, hrefOf(within(navigation).getByRole('link', { name }))!);
		await settle();
		close();
		backend.reads.length = 0;
	}
	const path = addresses.get(name)!;
	await open(search ? `${path}?${search}` : path, withLayout);
	await settle();
}

export const openChanges = (withLayout = false) => openSection('What changed', withLayout);
export const openTwoDays = (withLayout = false) =>
	openSection(
		'What changed',
		withLayout,
		new URLSearchParams({ since: TWO_DAYS_AGO, until: TODAY })
	);

/** A reason with what a test doesn't care about filled in. */
export function because(
	kind: Reason['kind'],
	account: string,
	effect: string,
	payees: string[] = []
): Reason {
	const query = changes.queryOf(account, TWO_DAYS_AGO, TODAY);
	return { kind, account, effect, payees, count: 1, query };
}

export function priced(asset: string, effect: string, more: Partial<PriceReason> = {}) {
	const usual = {
		quantity: '142',
		from_price: '310.2',
		to_price: '317.43',
		price_change_percent: '2.33',
		is_first: false
	};
	return { asset, effect, ...usual, ...more };
}

/** What a period came to. Everything else about it stays as if nothing had happened. */
export const from = (start: string, change: string, end: string): Partial<Change> => ({
	start: worth(start),
	change: worth(change),
	end: worth(end)
});

export function addAccounts(): void {
	const dollar = backend.addDollar();
	const fund = backend.addAsset('VTI', 'Total Market Fund');
	backend.addAccount({ name: 'Checking', bank: 'Ally Bank' }, [[dollar, ['2026-12-01', '900']]]);
	backend.addAccount({ name: 'Savings', bank: 'Ally Bank', kind: 'savings' });
	const brokerage = { name: 'Brokerage', bank: 'Vanguard', kind: 'investments' } as const;
	backend.addAccount(brokerage, [[fund, ['2026-12-01', '142']]]);
}

/** Two days with a gain, and one reason of each kind that the net worth can have. */
export function addTwoDays(): void {
	addAccounts();
	backend.addAsset('BTC', 'Bitcoin');
	changes.between(TWO_DAYS_AGO, TODAY, {
		...from('325640.12', '346.07', '325986.19'),
		money: {
			total: '-856.51',
			reasons: [
				because('spending', 'Expenses:Home:Mortgage', '-1704.75', ['Wells Fargo']),
				because('income', 'Income:Salary', '1000', ['Acme Corp']),
				because('spending', 'Expenses:Food:Groceries', '-96.4', ['Whole Foods', "Trader Joe's"]),
				because('unexplained', 'Equity:Unexplained changes', '-65.36'),
				because('added', 'Equity:Opening balances', '10')
			]
		},
		prices: {
			total: '1202.58',
			reasons: [
				priced('VTI', '1026.66'),
				priced('BTC', '175.92', {
					quantity: '0.0021',
					from_price: null,
					price_change_percent: null,
					is_first: true
				})
			]
		}
	});
}

/** The transactions behind the groceries of those two days, and one of the same kind before. */
export function addGroceries(): { wholeFoods: string; traderJoes: string; before: string } {
	const buy = (date: string, payee: string, amount: string) =>
		transactions.add(
			`${date} * ${payee}\n    Expenses:Food:Groceries  ${amount} USD\n    ${CHECKING}`
		);
	const before = buy('2026-12-22', 'Corner Market', '12.00');
	const wholeFoods = transactions.add(
		[
			'2026-12-23 * Whole Foods',
			'    Expenses:Food:Groceries  61.40 USD',
			'    Expenses:Household  18.60 USD',
			`    ${CHECKING}`
		].join('\n')
	);
	const traderJoes = buy('2026-12-24', "Trader Joe's", '35.00');
	transactions.behind(
		changes.queryOf('Expenses:Food:Groceries', TWO_DAYS_AGO, TODAY),
		{ [wholeFoods]: '-61.4', [traderJoes]: '-35' },
		'-96.4'
	);
	return { wholeFoods, traderJoes, before };
}

// Finding things

/** That the new figure was read once by itself, in few words, and not what else is on the page. */
export function expectSaidOnce(heard: string[], figure: string): void {
	const saying = heard.filter((words) => countAmount(words, figure) > 0);
	expect(saying, `"${figure}" in what was read: ${JSON.stringify(heard)}`).toHaveLength(1);
	expect(saying[0]!.length, `"${saying[0]}" is short`).toBeLessThanOrEqual(120);
}

export type TableName = 'Money' | 'Prices';
export const table = (name: TableName) => screen.getByRole('table', { name });
export const hasTable = (name: TableName) => screen.queryByRole('table', { name }) !== null;

/** What the page says outside of its tables and drawings, whose values say nothing here. */
export function said(): string {
	const copy = document.body.cloneNode(true) as HTMLElement;
	for (const element of copy.querySelectorAll('table, [role="table"], svg')) element.remove();
	return textOf(copy);
}

export const periodField = () => field('Period') as unknown as HTMLSelectElement;
export const viewField = () => field('View') as unknown as HTMLSelectElement;

/** Something with a name that isn't a table, such as a drawing, whatever kind of thing it is. */
export function drawing(name: string | RegExp): HTMLElement {
	const kinds = ['group', 'img', 'figure', 'region'];
	const found = kinds.flatMap((kind) => screen.queryAllByRole(kind, { name }));
	expect(found, `a drawing called ${name}`).toHaveLength(1);
	return found[0]!;
}

/** That nothing was drawn at a place that is no number. */
export function expectDrawable(): void {
	for (const drawn of document.querySelectorAll('svg')) {
		expect(drawn.outerHTML).not.toMatch(/NaN|Infinity|undefined|null/);
	}
}

/** What was last asked for at an address, by its parameters. */
export function asked(path: string): Record<string, string> | undefined {
	const last = backend.reads.filter((read) => read.split('?')[0] === path).at(-1);
	if (last === undefined) return undefined;
	return Object.fromEntries(new URLSearchParams(last.split('?')[1] ?? ''));
}

/** The period that the page last asked about, and the account if it is only about one. */
export const askedChange = () => asked('/api/changes');

// Doing things

export async function choosePeriod(name: string): Promise<void> {
	await choose(periodField(), name);
	await settle();
}

/** Fills in a day as the browser's own field does, and leaves it. */
export async function pickDay(input: HTMLInputElement, day: string): Promise<void> {
	expect(input.type).toBe('date');
	await type(input, day);
	await fireEvent.blur(input);
	await settle();
}

export async function customFrom(): Promise<HTMLInputElement> {
	await choosePeriod('Custom');
	return field('From');
}
