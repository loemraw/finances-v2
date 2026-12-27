import type { Span } from '$lib/ui';
import { readLine, type Piece } from './lines';

/** Each number with its asset. */
const AMOUNTS = /[-+]?\d[\d.,]*(?:\s*(?:"[^"]*"|[^\s\d"@={}]+))?/g;

/** Colors for the parts of a line, which only help to tell them apart. */
export function paintLine(line: string, number: number, id: string): Span[] {
	const pieces = readLine(line, number);
	const spans: Span[] = Object.entries(pieces)
		.filter(([, { from, to }]) => from < to)
		.map(([part, { from, to }]) => ({ from, to, class: `ui-editor__${part}` }));
	const { account, amount } = pieces;
	const steps = account ? find(/[^:]+:/g, account, 'ui-editor__step') : [];
	const amounts = amount ? find(AMOUNTS, amount, 'ui-editor__whole') : [];
	const place = number === 1 && pieces.comment ? findId(line, pieces.comment.from, id) : null;
	return [
		...spans,
		...steps,
		...amounts,
		...(place ? [{ ...place, class: 'ui-editor__id', short: 'id' }] : [])
	].sort((a, b) => a.from - b.from || b.to - a.to);
}

/** Where something is in a piece, so that a line that goes on below breaks in the right places. */
const find = (what: RegExp, { from, text }: Piece, name: string): Span[] =>
	[...text.matchAll(what)].map(({ index, 0: found }) => ({
		from: from + index,
		to: from + index + found.length,
		class: name
	}));

/** Where the transaction's own id is. One that something was added to isn't its own any more. */
function findId(line: string, from: number, id: string): { from: number; to: number } | null {
	const tag = `id:${id}`;
	const at = line.indexOf(tag, from);
	const isWhole = /^\s*(?:,|$)/.test(line.slice(at + tag.length));
	return at > 0 && /[;,\s]/.test(line.charAt(at - 1)) && isWhole
		? { from: at, to: at + tag.length }
		: null;
}
