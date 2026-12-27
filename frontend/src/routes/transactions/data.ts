import { api, ApiError, isUnanswered, reasonFor, unwrap, type Schemas } from '$lib/api/client';
import {
	loadBook,
	loadProblem,
	withBook,
	type Asset,
	type Book,
	type Failed,
	type Fetch,
	type Ready
} from '$lib/books/book';
import { formatChange, formatList, formatQuantity, formatRecentDate } from '$lib/format';
import { parseQuantity } from '$lib/input';
import type { SelectGroup } from '$lib/ui';
import { unknownName } from '$lib/unknown';
import { isZero, loadAccounts, type Account } from '../accounts/data';
import type { Outcome } from './shown';

export type Transaction = Schemas['TransactionOut'];
export type Transactions = Schemas['TransactionsOut'];
export type Entry = Schemas['EntryOut'];
export type Reading = Schemas['ReadingOut'];
type Amount = Schemas['AmountOut'];

/** The search for everything to review. */
export const TO_REVIEW = 'status:!';

export const HELP_ADDRESS = 'https://hledger.org/hledger.html#queries';

/** The rows of a page, and the most that the backend sends at once. */
const PAGE = 100;
const MOST = 1000;

/** What an own account is called, and what it is. */
export interface OwnAccount extends Pick<Account, 'name' | 'bank' | 'kind'> {
	/** Its name, with the bank if another account has the same name. */
	title: string;
	isClosed: boolean;
}

/** What the rows, the pickers and the labels need to say what things are called. */
export interface Names {
	/** By id. */
	accounts: Map<string, OwnAccount>;
	categories: string[];
}

/** What else can be typed in a text. */
export interface Words {
	/** The most used first. */
	payees: string[];
	/** The main one first. */
	assets: Pick<Asset, 'symbol' | 'name'>[];
}

/** What a list was opened from. Each transaction then says which part of it counted there. */
export interface Figure {
	name: string;
	/** What it's in. */
	main: string | null;
}

export type ListPage = { q: string } & (
	| {
			state: 'ready';
			askedAt: number;
			list: Transactions;
			categories: string[];
			figure: Figure | null;
	  }
	/** hledger doesn't understand the search. */
	| { state: 'refused'; reason: string }
	| Failed
);
export type NewPage = Ready<{ book: Book; names: Names; active: Account[] }> | Failed;

export function loadList(
	q: string,
	{ before, limit = PAGE, counted }: { before?: string; limit?: number; counted?: boolean },
	fetch?: Fetch
): Promise<Transactions> {
	const query = {
		q,
		before,
		limit: Math.min(Math.max(limit, PAGE), MOST),
		counted: counted || undefined
	};
	return unwrap(api.GET('/api/transactions', { params: { query }, fetch }));
}

/** As many rows as are shown already, which can be more than the backend sends at once. */
export async function loadRows(q: string, count: number, counted?: boolean): Promise<Transactions> {
	const list = await loadList(q, { limit: count, counted });
	while (list.next !== null && list.transactions.length < count) {
		const limit = count - list.transactions.length;
		const older = await loadList(q, { before: list.next, limit, counted });
		list.transactions.push(...older.transactions);
		list.next = older.next;
	}
	return list;
}

/** The search for an amount, if that's what was typed, such as "48.59", "$500" or ">500". */
export function amountSearch(typed: string): string | null {
	const [, comparison = '', sign = '', number = ''] =
		/^([<>]=?)?\s*([-\u2212]?)\s*\p{Sc}?\s*(\S+)$/u.exec(typed.trim()) ?? [];
	const amount = parseQuantity(sign + number);
	return amount === null ? null : `amt:${comparison}${amount}`;
}

export async function loadCategories(fetch?: Fetch): Promise<string[]> {
	const { categories } = await unwrap(api.GET('/api/categories', { fetch }));
	return categories.map(({ id }) => id);
}

/** The rows alone. What the accounts are called takes longer, so the page asks for it itself. */
export async function loadListPage(
	q: string,
	name: string | null,
	fetch?: Fetch
): Promise<ListPage> {
	const askedAt = performance.now();
	const categories = loadCategories(fetch);
	categories.catch(() => {});
	try {
		const [list, figure] = await Promise.all([
			loadList(q, { counted: name !== null }, fetch),
			name === null ? null : loadBook(fetch).then(({ main }) => ({ name, main }))
		]);
		return { q, state: 'ready', askedAt, list, categories: await categories, figure };
	} catch (err) {
		const reason = reasonFor(err);
		const problem = await loadProblem(fetch);
		return q && reason !== problem && err instanceof ApiError && err.status === 422
			? { q, state: 'refused', reason }
			: { q, state: 'failed', problem, reason };
	}
}

/** From the last time, so that names don't change while someone is looking. */
let knownNames: Names['accounts'] = new Map();

export function lastAccountNames(): Names['accounts'] {
	return knownNames;
}

export async function loadAccountNames(): Promise<Names['accounts']> {
	try {
		knownNames = nameAccounts((await loadAccounts()).accounts);
	} catch {
		// The rows go without them, by a longer name.
	}
	return knownNames;
}

export function loadNewPage(fetch?: Fetch): Promise<NewPage> {
	return withBook<NewPage>(fetch, async (loading) => {
		const [book, { accounts }, categories] = await Promise.all([
			loading,
			loadAccounts(fetch),
			loadCategories(fetch)
		]);
		knownNames = nameAccounts(accounts);
		const names = { accounts: knownNames, categories };
		const active = accounts.filter((account) => account.closed === null);
		return { state: 'ready', problem: book.problem, book, names, active };
	});
}

export async function loadEntry(id: string): Promise<Entry> {
	const entry = await unwrap(
		api.GET('/api/entries/{entry_id}', { params: { path: { entry_id: id } } })
	);
	return withPlainLines(entry);
}

/** With one kind of line ends, whatever the file has. The backend sees no difference. */
export const withPlainLines = (entry: Entry): Entry => ({
	...entry,
	text: entry.text.replaceAll('\r\n', '\n')
});

/** From the last time, for the moment until they're loaded again. */
let knownWords: Words = { payees: [], assets: [] };

export function lastWords(): Words {
	return knownWords;
}

export async function loadWords(): Promise<Words> {
	try {
		const [{ payees }, { main, assets }] = await Promise.all([
			unwrap(api.GET('/api/payees')),
			loadBook()
		]);
		knownWords = {
			payees: payees.map(({ name }) => name),
			assets: assets.toSorted((a, b) => Number(b.symbol === main) - Number(a.symbol === main))
		};
	} catch {
		// They can still be typed in full.
	}
	return knownWords;
}

/** What could be the other half of a transaction, if that's half of a move. */
export async function loadHalves(id: string): Promise<Transaction[]> {
	const { transactions } = await unwrap(
		api.GET('/api/transactions/{entry_id}/halves', { params: { path: { entry_id: id } } })
	);
	return transactions;
}

/** How hledger reads a text for a transaction, before it's saved. */
export async function readUnsaved(id: string, text: string, signal: AbortSignal): Promise<Reading> {
	try {
		return await unwrap(api.POST('/api/entries/read', { body: { id, text }, signal }));
	} catch (err) {
		if (err instanceof ApiError && err.status === 422) {
			// It isn't a single transaction, so hledger isn't even asked.
			return { review: null, parts: [], problem: { message: err.message, line: null } };
		}
		throw err;
	}
}

/** Accounts by their name, with the bank if another one has the same. */
export function nameAccounts(accounts: Account[]): Names['accounts'] {
	const seen = new Map<string, number>();
	for (const { name } of accounts) {
		seen.set(name.toLowerCase(), (seen.get(name.toLowerCase()) ?? 0) + 1);
	}
	return new Map(
		accounts.map(({ id, name, bank, kind, closed }) => {
			const isShared = (seen.get(name.toLowerCase()) ?? 0) > 1;
			const title = isShared && bank ? `${bank} ${name}` : name;
			return [id, { name, bank, kind, title, isClosed: closed !== null }];
		})
	);
}

/** What people call an own account or a category: "Checking", or "Food: Groceries". */
export function nameOf(id: string, names: Names): string {
	return (
		names.accounts.get(id)?.title ??
		unknownName(id) ??
		id.replace(/^(?:Income|Expenses|Assets|Liabilities):/, '').replaceAll(':', ': ')
	);
}

/** The two groups of the picker. Something may have the same name in both. */
export const DIRECTIONS = [
	{ value: 'Expenses', label: 'Money out' },
	{ value: 'Income', label: 'Money in' }
];

export function groupCategories(names: Names): SelectGroup[] {
	return DIRECTIONS.map(({ value: root, label }) => ({
		label,
		options: names.categories
			.filter((id) => id.startsWith(`${root}:`))
			.map((id) => ({ value: id, label: nameOf(id, names) }))
	})).filter(({ options }) => options.length > 0);
}

/** "Whole Foods, Dec 1", which tells rows apart. */
export function titleOf({ payee, date }: Pick<Transaction, 'payee' | 'date'>): string {
	return `${payee || 'No payee'}, ${formatRecentDate(date)}`;
}

/** What an own account is called on its own, such as "Sapphire at Chase". */
export function withBank({ name, bank }: Pick<OwnAccount, 'name' | 'bank'>): string {
	return bank ? `${name} at ${bank}` : name;
}

/** Such as "Payment Thank You, Dec 23, Sapphire at Chase". */
export function describeHalf(half: Transaction, names: Names): string {
	const [id = ''] = half.accounts;
	const own = names.accounts.get(id);
	return `${titleOf(half)}, ${own ? withBank(own) : nameOf(id, names)}`;
}

/** The only category, if that is something to choose. Not for a split, a move or a trade. */
export function categoryToChoose({ kind, categories, postings }: Transaction): string | null {
	const [only] = categories;
	const parts = postings.filter((part) => part.account === only);
	return kind !== 'move' && kind !== 'trade' && categories.length === 1 && parts.length === 1
		? (only ?? null)
		: null;
}

/** Even two postings to the same category are two parts of a split. */
export function splitParts({ categories, postings }: Transaction) {
	const parts = postings.filter((part) => categories.includes(part.account));
	return parts.length > 1 ? parts : [];
}

/** Keep every digit of a posting, including fractions smaller than a cent. */
export function exactChange({ quantity, asset }: Amount): string {
	return formatChange(quantity, asset, quantity.split('.')[1]?.length);
}

/** The change on our side has the opposite sign to the category posting. */
export function describePart({ quantity, asset }: Amount): string {
	const signed = isZero(quantity)
		? '0'
		: quantity.startsWith('-')
			? quantity.slice(1)
			: `-${quantity}`;
	return exactChange({ quantity: signed, asset });
}

const isLess = ({ quantity }: Amount) => quantity.startsWith('-');
const unsigned = ({ quantity, asset }: Amount) => ({ asset, quantity: quantity.replace('-', '') });

/** Where a move goes from and to, or just the own accounts of anything else. */
export function describeAccounts(transaction: Transaction, names: Names): string {
	const { kind, accounts, postings } = transaction;
	const called = (ids: string[]) => formatList([...new Set(ids)].map((id) => nameOf(id, names)));
	if (kind === 'move') {
		const from = postings.filter((part) => isLess(part.amount)).map((part) => part.account);
		const to = postings.filter((part) => !isLess(part.amount)).map((part) => part.account);
		if (from.length > 0 && to.length > 0) {
			return `${called(from)} → ${called(to)}`;
		}
	}
	return called(accounts);
}

/** What it changes, one line for each asset. A move has no sign, and a trade shows both sides. */
export function describeChange({ kind, change, postings }: Transaction): string[] {
	const [first] = postings;
	if (first && postings.every(({ amount }) => isZero(amount.quantity))) {
		return [formatChange('0', first.amount.asset)];
	}
	if (kind === 'trade') {
		const sides = [change.filter(isLess), change.filter((amount) => !isLess(amount))];
		return [
			sides
				.filter((side) => side.length > 0)
				.map((side) => side.map(unsigned).map(write).join(' + '))
				.join(' → ')
		];
	}
	if (kind === 'move') {
		// Both sides are the same, so the shorter one says it without adding anything up.
		const from = postings.filter((part) => isLess(part.amount));
		const to = postings.filter((part) => !isLess(part.amount));
		return (to.length > 0 && to.length < from.length ? to : from).map(({ amount }) => {
			const { quantity, asset } = unsigned(amount);
			return formatChange(quantity, asset);
		});
	}
	return change.map(({ quantity, asset }) => formatChange(quantity, asset));
}

export const write = ({ quantity, asset }: Amount) => `${formatQuantity(quantity, asset)} ${asset}`;

export interface Failure {
	reason: string;
	/** The transaction changed in the meantime. */
	isStale: boolean;
	/** No answer came, so it may be saved all the same. */
	isUnclear: boolean;
}

/** `stale` is how the backend says that it changed. */
export function readFailure(err: unknown, stale = [409]): Failure {
	const isStale = err instanceof ApiError && stale.includes(err.status);
	const reason = isStale ? 'This changed since you opened it.' : reasonFor(err);
	return { reason, isStale, isUnclear: isUnanswered(err) };
}

/** What a failed save leaves behind, for when the page can't load again to show it. */
export function outcomeOf({ isUnclear }: Failure): Outcome {
	const text = isUnclear ? "It isn't clear whether that was saved" : 'Nothing was saved';
	return { text, isSaved: false };
}
