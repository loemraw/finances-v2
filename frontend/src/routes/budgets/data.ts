import { api, unwrap, type Schemas } from '$lib/api/client';
import { withBook, type Asset, type Failed, type Fetch, type Ready } from '$lib/books/book';
import { parseAmount, today } from '$lib/input';
import type { SelectGroup } from '$lib/ui';
import { unknownName } from '$lib/unknown';
import { loadAccounts, type Account } from '../accounts/data';

export type Budget = Schemas['BudgetOut'];
export type Line = Schemas['LineOut'];
export type Target = Schemas['TargetOut'];
export type Total = Schemas['TotalOut'];

/** What happened in a month, and its targets. This month if none is given. */
export function loadBudget(month: string | null, fetch?: Fetch): Promise<Budget> {
	return unwrap(api.GET('/api/budget', { params: { query: { month } }, fetch }));
}

/** Set what a place should come to, or remove that. */
export async function saveTarget(target: Schemas['TargetIn']): Promise<void> {
	await unwrap(api.PUT('/api/budget/target', { body: target }));
}

export interface BudgetData {
	budget: Budget;
	main: string;
	assets: Asset[];
	accounts: Account[];
	/** When this was asked for, on the browser's own clock. */
	askedAt: number;
}

/** There is nothing to show without a main asset, or without an everyday account. */
export type BudgetPage =
	| Ready<BudgetData>
	| { state: 'no-main'; problem: string | null }
	| { state: 'no-everyday'; problem: string | null }
	| (Failed & {
			/** The address has something else than a month, so trying again is no use. */
			isNoMonth?: boolean;
	  });

/** The months that the backend has figures for. */
const MONTH = /^[1-8]\d{3}-(0[1-9]|1[0-2])$/;

export async function loadBudgetPage(month: string | null, fetch?: Fetch): Promise<BudgetPage> {
	const askedAt = performance.now();
	const page = await withBook<BudgetPage>(fetch, async (loading) => {
		// The backend refuses to give a budget without a main asset, so that is known first.
		const budget = loading.then(({ main }) => (main === null ? null : loadBudget(month, fetch)));
		const [{ main, assets, problem }, { accounts }, loaded] = await Promise.all([
			loading,
			loadAccounts(fetch),
			budget
		]);
		if (main === null || loaded === null) {
			return { state: 'no-main', problem };
		}
		if (!accounts.some((account) => account.everyday)) {
			return { state: 'no-everyday', problem };
		}
		return { state: 'ready', problem, budget: loaded, main, assets, accounts, askedAt };
	});
	return page.state === 'failed' && month !== null && !MONTH.test(month)
		? { ...page, isNoMonth: true }
		: page;
}

/** The month today is in, as "2026-12". */
export function thisMonth(): string {
	return today().slice(0, 7);
}

/** The month so many months after another one, or before it. */
export function monthAfter(month: string, count: number): string {
	const [year = 0, number = 1] = month.split('-').map(Number);
	const months = year * 12 + number - 1 + count;
	const parts = [Math.floor(months / 12), (months % 12) + 1];
	return `${String(parts[0]).padStart(4, '0')}-${String(parts[1]).padStart(2, '0')}`;
}

export function monthAddress(month: string): string {
	return `/budgets?month=${month}`;
}

/** The Transactions page with a search. */
export function searchAddress(query: string): string {
	return `/transactions?q=${encodeURIComponent(query)}`;
}

export function isCategory(id: string): boolean {
	return /^(income|expenses):/i.test(id);
}

function isIncome(id: string): boolean {
	return /^income:/i.test(id);
}

/** Whether it's for an account that has become an everyday one, so nothing counts toward it. */
export function isIdle(line: Line, accounts: Account[]): boolean {
	return accounts.some((account) => account.id === line.id && account.everyday);
}

/** Whether a target for one of them would also count in the other's. The backend refuses that. */
export function addUp(one: string, other: string): boolean {
	return one === other || one.startsWith(`${other}:`) || other.startsWith(`${one}:`);
}

/** What people call a line: "Food: Groceries" for a category, and otherwise the account's name. */
export function placeName(id: string, accounts: Account[]): string {
	const account = isCategory(id) ? undefined : accounts.find((account) => account.id === id);
	if (!account) {
		return unknownName(id) ?? id.slice(id.indexOf(':') + 1).replaceAll(':', ': ');
	}
	const isShared = accounts.some(({ id, name }) => id !== account.id && name === account.name);
	return isShared && account.bank ? `${account.name} at ${account.bank}` : account.name;
}

/** The same for something that a line sums up, which is listed under it. */
export function partName(id: string, line: Line, accounts: Account[]): string {
	if (id === line.id) {
		return `${placeName(id, accounts)} itself`;
	}
	if (isCategory(id)) {
		return id.startsWith(`${line.id}:`)
			? id.slice(line.id.length + 1).replaceAll(':', ': ')
			: placeName(id, accounts);
	}
	const loans = line.parts.filter((part) =>
		accounts.some((account) => account.id === part.id && account.kind === 'loan')
	);
	if (!loans.some((loan) => loan.id === id)) {
		return placeName(id, accounts);
	}
	return loans.length > 1 ? `Principal of ${placeName(id, accounts)}` : 'Principal';
}

/** Places to choose from. Under Income and Expenses may be categories of the same name. */
export function groupPlaces(ids: string[], accounts: Account[]): SelectGroup[] {
	const group = (label: string, fits: (id: string) => boolean) => ({
		label,
		options: ids.filter(fits).map((id) => ({ value: id, label: placeName(id, accounts) }))
	});
	return [
		group('Money out', (id) => isCategory(id) && !isIncome(id)),
		group('Money in', isIncome),
		group('Accounts', (id) => !isCategory(id))
	].filter(({ options }) => options.length > 0);
}

/** Without its sign. */
export function size(amount: string): string {
	return amount.replace(/^-/, '');
}

/** Which way a plain amount goes. */
export function plainDirection(id: string): 'in' | 'out' {
	return isIncome(id) ? 'in' : 'out';
}

/** A typed target, signed as in transactions, or null if it isn't a number. */
export function readTarget(text: string, id: string): string | null {
	const [, sign = '', digits = ''] = /^([-+\u2212]?)\s*(\S*)$/.exec(text.trim()) ?? [];
	const amount = parseAmount(digits);
	const isOut = sign ? sign !== '+' : plainDirection(id) === 'out';
	return isOut && amount !== null && amount !== '0' ? `-${amount}` : amount;
}

/** A target as someone would type it. */
export function typedTarget(amount: string, id: string): string {
	const direction = amount.startsWith('-') ? 'out' : 'in';
	if (amount === '0' || direction === plainDirection(id)) {
		return size(amount);
	}
	return direction === 'in' ? `+${amount}` : amount;
}
