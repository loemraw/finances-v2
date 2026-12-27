import { api, reasonFor, unwrap, type Schemas } from '$lib/api/client';

export type Book = Schemas['BookOut'];
export type Asset = Schemas['AssetOut'];

/** The `fetch` of a `load` function. Without one, the API client's own is used. */
export type Fetch = typeof globalThis.fetch;

/** The main asset, all assets and banks, and what is wrong with the books, if anything. */
export function loadBook(fetch?: Fetch): Promise<Book> {
	return unwrap(api.GET('/api/book', { fetch }));
}

/** What is wrong with the books. A page that shows nothing else works without an answer. */
export async function loadProblem(fetch?: Fetch): Promise<string | null> {
	try {
		return (await loadBook(fetch)).problem;
	} catch {
		return null;
	}
}

/** What a page that needs the books shows, with what is wrong with them. */
export type Ready<T> = { state: 'ready'; problem: string | null } & T;
export type Failed = { state: 'failed'; problem: string | null; reason: string };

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
