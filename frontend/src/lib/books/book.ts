import { api, unwrap, type Schemas } from '$lib/api/client';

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
