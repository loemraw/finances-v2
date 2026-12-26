import { reasonFor } from '$lib/api/client';
import { withBook, type Book, type Failed, type Fetch, type Ready } from '$lib/books/book';
import { accountSearch } from '$lib/navigation';
import { isCategory, loadBudget } from '../budgets/data';
import {
	isZero,
	loadAccount,
	loadAccounts,
	loadRegister,
	type Account,
	type Accounts,
	type RegisterEntry
} from './data';

/**
 * What each page shows. Its `load` gets this before the page appears, and the page gets it again
 * to refresh. A failure is part of the result, so that the page can show it.
 */
type NotFound = { state: 'not-found'; problem: string | null };

export type ListPage = Ready<{ book: Book; list: Accounts }> | Failed;
export type NewPage = Ready<{ banks: string[] }> | Failed;
export type EditPage = Ready<EditData> | NotFound | Failed;
export type AccountPage = Ready<AccountData> | NotFound | Failed;

export interface EditData {
	account: Account;
	banks: string[];
	/** The categories that the budget can show it under, or null if there is no budget. */
	categories: string[] | null;
}

export interface AccountData {
	book: Book;
	account: Account;
	/** What finds everything in it. */
	search: string;
	/** Of one holding, or null if the account has none. */
	history: HoldingHistory | null;
}

/** What happened to one holding. */
export interface HoldingHistory {
	asset: string;
	/** Newest first, or null if they couldn't be loaded. */
	entries: RegisterEntry[] | null;
	/** Where the older entries go on, if there are any. */
	next: string | null;
	problem: string | null;
}

export function loadListPage(fetch?: Fetch): Promise<ListPage> {
	return withBook<ListPage>(fetch, async (loading) => {
		const [book, list] = await Promise.all([loading, loadAccounts(fetch)]);
		return { state: 'ready', problem: book.problem, book, list };
	});
}

export function loadNewPage(fetch?: Fetch): Promise<NewPage> {
	return withBook<NewPage>(fetch, async (loading) => {
		const { banks, problem } = await loading;
		return { state: 'ready', problem, banks };
	});
}

export function loadEditPage(id: string, fetch?: Fetch): Promise<EditPage> {
	return withBook<EditPage>(fetch, async (loading) => {
		const [{ banks, problem }, account, categories] = await Promise.all([
			loading,
			loadAccount(id, fetch),
			loadCategories(loading, fetch)
		]);
		return account === null
			? { state: 'not-found', problem }
			: { state: 'ready', problem, account, banks, categories };
	});
}

async function loadCategories(loading: Promise<Book>, fetch?: Fetch): Promise<string[] | null> {
	const { main } = await loading;
	return main === null ? null : (await loadBudget(null, fetch)).targetable.filter(isCategory);
}

/** With the history of the given asset, or of the first one there is any of. */
export function loadAccountPage(
	id: string,
	asset: string | null,
	fetch?: Fetch
): Promise<AccountPage> {
	return withBook<AccountPage>(fetch, async (loading) => {
		// All of them take no longer than one, and the search depends on what the others are called.
		const [book, { accounts }] = await Promise.all([loading, loadAccounts(fetch)]);
		const { problem } = book;
		const account = accounts.find((account) => account.id === id);
		if (!account) {
			return { state: 'not-found', problem };
		}
		const shown =
			account.holdings.find((holding) => holding.asset === asset) ??
			account.holdings.find((holding) => !isZero(holding.quantity)) ??
			account.holdings[0];
		const history = shown ? await loadHistory(account.id, shown.asset, fetch) : null;
		const search = accountSearch(
			id,
			accounts.map((account) => account.id)
		);
		return { state: 'ready', problem, book, account, search, history };
	});
}

/** A failure is part of the result, because the rest of the page can be shown without it. */
export async function loadHistory(
	id: string,
	asset: string,
	fetch?: Fetch
): Promise<HoldingHistory> {
	try {
		return { asset, ...(await loadRegister(id, asset, undefined, fetch)), problem: null };
	} catch (err) {
		return { asset, entries: null, next: null, problem: reasonFor(err) };
	}
}
