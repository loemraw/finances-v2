import type { Span } from '$lib/ui';
import { readLine, type Piece } from './lines';

/** Each number with its asset. */
const AMOUNTS = /[-+]?\d[\d.,]*(?:\s*(?:"[^"]*"|[^\s\d"@={}]+))?/g;

/** Colors for the parts of a line, which only help to tell them apart. */
export function paintLine(line: string, number: number): Span[] {
	const pieces = readLine(line, number);
	const spans: Span[] = Object.entries(pieces)
		.filter(([, { from, to }]) => from < to)
		.map(([part, { from, to }]) => ({ from, to, class: `ui-editor__${part}` }));
	const { account, amount } = pieces;
	const steps = account ? find(/[^:]+:/g, account, 'ui-editor__step') : [];
	const amounts = amount ? find(AMOUNTS, amount, 'ui-editor__whole') : [];
	return [...spans, ...steps, ...amounts].sort((a, b) => a.from - b.from || b.to - a.to);
}

/** Where something is in a piece, so that a line that goes on below breaks in the right places. */
const find = (what: RegExp, { from, text }: Piece, name: string): Span[] =>
	[...text.matchAll(what)].map(({ index, 0: found }) => ({
		from: from + index,
		to: from + index + found.length,
		class: name
	}));
