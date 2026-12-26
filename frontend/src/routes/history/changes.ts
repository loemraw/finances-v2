import { api, reasonFor, unwrap, type Schemas } from '$lib/api/client';
import { loadProblem, type Fetch } from '$lib/books/book';

export type Change = Schemas['ChangeOut'];
export type Changes = Schemas['HistoryOut'];

/** The changes, newest first, from the one after `before` on. */
export function loadChanges(before?: string, fetch?: Fetch): Promise<Changes> {
	return unwrap(api.GET('/api/history', { params: { query: { before } }, fetch }));
}

export type HistoryPage = { problem: string | null } & (
	{ state: 'ready'; list: Changes } | { state: 'failed'; reason: string }
);

export async function loadHistoryPage(fetch?: Fetch): Promise<HistoryPage> {
	const [problem, result] = await Promise.all([
		loadProblem(fetch),
		loadChanges(undefined, fetch).then(
			(list) => ({ state: 'ready' as const, list }),
			(err: unknown) => ({ state: 'failed' as const, reason: reasonFor(err) })
		)
	]);
	return { problem, ...result };
}

export interface ChangedFile {
	name: string;
	/** Of each piece that changed, its lines with a few around them. */
	lines: { kind: 'added' | 'removed' | 'same' | 'gap'; text: string }[];
}

/** What a change did to each file, from git's text for it. */
export function readDiff(diff: string): ChangedFile[] {
	const files: ChangedFile[] = [];
	let isInFile = false;
	for (const line of diff.split('\n')) {
		const file = files.at(-1);
		if (line.startsWith('diff --git ')) {
			// The names are the same, because the app never renames a file.
			const name = / "?b\/(.*)$/.exec(line)?.[1] ?? '';
			files.push({ name: name.replace(/"$/, ''), lines: [] });
			isInFile = false;
		} else if (line.startsWith('@@')) {
			if (isInFile) {
				file?.lines.push({ kind: 'gap', text: '…' });
			}
			isInFile = true;
		} else if (file && isInFile && line && !line.startsWith('\\')) {
			const kind = line[0] === '+' ? 'added' : line[0] === '-' ? 'removed' : 'same';
			file.lines.push({ kind, text: line.slice(1) });
		}
	}
	return files;
}
