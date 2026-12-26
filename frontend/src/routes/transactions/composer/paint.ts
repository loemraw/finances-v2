import type { Span } from '$lib/ui';
import { readLine, type Piece } from './lines';

/** Colors for the parts of a line, which only help to tell them apart. */
export function paintLine(line: string, number: number, id: string): Span[] {
	const pieces = readLine(line, number);
	const spans: Span[] = Object.entries(pieces)
		.filter(([, { from, to }]) => from < to)
		.map(([part, { from, to }]) => ({ from, to, class: `ui-editor__${part}` }));
	const amounts = pieces.amount ? findAmounts(pieces.amount) : [];
	const place = number === 1 && pieces.comment ? findId(line, pieces.comment.from, id) : null;
	return [
		...spans,
		...amounts,
		...(place ? [{ ...place, class: 'ui-editor__id', short: 'id' }] : [])
	].sort((a, b) => a.from - b.from || b.to - a.to);
}

/** Each number with its asset, which stay on one line together. */
function findAmounts({ from, text }: Piece): Span[] {
	return [...text.matchAll(/[-+]?\d[\d.,]*(?:\s*(?:"[^"]*"|[^\s\d"@={}]+))?/g)].map((found) => ({
		from: from + found.index,
		to: from + found.index + found[0].length,
		class: 'ui-editor__whole'
	}));
}

/** Where the transaction's own id is. One that something was added to isn't its own any more. */
function findId(line: string, from: number, id: string): { from: number; to: number } | null {
	const tag = `id:${id}`;
	const at = line.indexOf(tag, from);
	const isWhole = /^\s*(?:,|$)/.test(line.slice(at + tag.length));
	return at > 0 && /[;,\s]/.test(line.charAt(at - 1)) && isWhole
		? { from: at, to: at + tag.length }
		: null;
}
