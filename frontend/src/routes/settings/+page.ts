import { loadProblem } from '$lib/books/book';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ fetch }) => ({ problem: await loadProblem(fetch) });
