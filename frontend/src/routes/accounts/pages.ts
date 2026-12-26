import { reasonFor } from '$lib/api/client';
import { loadBook, type Book, type Fetch } from '$lib/books/book';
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
export type Ready<T> = { state: 'ready'; problem: string | null } & T;
export type Failed = { state: 'failed'; problem: string | null; reason: string };
type NotFound = { state: 'not-found'; problem: string | null };

export type ListPage = Ready<{ book: Book; list: Accounts }> | Failed;
export type NewPage = Ready<{ banks: string[] }> | Failed;
export type EditPage = Ready<{ account: Account; banks: string[] }> | NotFound | Failed;
export type AccountPage = Ready<AccountData> | NotFound | Failed;

export interface AccountData {
	book: Book;
	account: Account;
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

/** Read what a page needs along with the book, which every page needs to say what's wrong. */
export async function withBook<T>(
	fetch: Fetch | undefined,
	read: (book: Promise<Book>) => Promise<T>
): Promise<T | Failed> {
	const book = loadBook(fetch);
	try {
		return await read(book);
	} catch (err) {
		const problem = await book.then(
			({ problem }) => problem,
			() => null
		);
		return { state: 'failed', problem, reason: reasonFor(err) };
	}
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
		const [{ banks, problem }, account] = await Promise.all([loading, loadAccount(id, fetch)]);
		return account === null
			? { state: 'not-found', problem }
			: { state: 'ready', problem, account, banks };
	});
}

/** With the history of the given asset, or of the first one there is any of. */
export function loadAccountPage(
	id: string,
	asset: string | null,
	fetch?: Fetch
): Promise<AccountPage> {
	return withBook<AccountPage>(fetch, async (loading) => {
		const [book, account] = await Promise.all([loading, loadAccount(id, fetch)]);
		const { problem } = book;
		if (account === null) {
			return { state: 'not-found', problem };
		}
		const shown =
			account.holdings.find((holding) => holding.asset === asset) ??
			account.holdings.find((holding) => !isZero(holding.quantity)) ??
			account.holdings[0];
		const history = shown ? await loadHistory(account.id, shown.asset, fetch) : null;
		return { state: 'ready', problem, book, account, history };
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
