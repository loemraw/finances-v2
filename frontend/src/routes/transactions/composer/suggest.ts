import type { Suggestion, Suggestions } from '$lib/ui';
import { nameOf, type Names, type Words } from '../data';
import { isCategory, readLine, writeAsset, type Piece } from './lines';

/** What a button asks for. Otherwise it's whatever fits. */
export type Wanted = 'another account' | 'category';

export interface Place {
	line: string;
	/** From 1. */
	number: number;
	/** Where in the line someone is typing. */
	at: number;
	/** Someone wants to see the list, also before they have typed anything. */
	isAsked: boolean;
	wanted: Wanted | null;
}

interface Known {
	names: Names;
	words: Words;
	/** The accounts that the text has already. */
	present: string[];
	/** Take up a category that isn't in the books. */
	onnew: (category: string) => void;
}

interface Choice extends Suggestion {
	/** What it can be found by, besides its name and its text. */
	also?: string;
}

/** What fits where someone is typing. */
export function suggestFor(place: Place, known: Known): Suggestions | null {
	const { line, number, at } = place;
	const { payee, account, amount } = readLine(line, number);
	if (payee) {
		// It starts a space after what's before it.
		const isThere = payee.from > 0 && /\s/.test(line.charAt(payee.from - 1));
		return isThere && isIn(payee, place) ? suggestPayee(payee, place, known) : null;
	}
	if (amount && at >= amount.from) {
		return isIn(amount, place) ? suggestAsset(line.slice(amount.from, at), place, known) : null;
	}
	if (account) {
		return isIn(account, place) ? suggestAccount(account, place, known) : null;
	}
	const isEmpty = number > 1 && /^\s+$/.test(line);
	return isEmpty ? suggestAccount({ from: at, to: at, text: '' }, place, known) : null;
}

/** Whether someone is typing in it, or right after it. */
const isIn = ({ from, to }: Piece, { line, at }: Place) =>
	at >= from && line.slice(to, at).trim() === '';

function suggestPayee(piece: Piece, place: Place, { words }: Known): Suggestions | null {
	const choices = words.payees.map((name) => ({ name, text: name }));
	return offer(piece, place, choices, piece.text);
}

function suggestAsset(typed: string, place: Place, { words }: Known): Suggestions | null {
	const [, space = '', symbol] =
		/(?:^|[\s@=])[-+]?\d[\d.,]*(\s*)("?[^\s\d"@=;]*)$/.exec(typed) ?? [];
	if (symbol === undefined || (!space && !symbol && !place.isAsked)) {
		return null;
	}
	const { line, at } = place;
	const [after = ''] = /^[^\s\d"@=;]*"?/.exec(line.slice(at)) ?? [];
	const from = at - symbol.length;
	const piece = { from, to: at + after.length, text: line.slice(from, at + after.length) };
	const choices = words.assets.map(({ symbol: name, name: detail }) => ({
		name,
		text: `${space ? '' : ' '}${writeAsset(name)}`,
		detail: detail ?? undefined
	}));
	const found = offer(piece, { ...place, isAsked: true }, choices, piece.text);
	const isWhole = words.assets.some(({ symbol: name }) => name === piece.text.replace(/"/g, ''));
	return isWhole && !place.isAsked ? null : found;
}

function suggestAccount(piece: Piece, place: Place, known: Known): Suggestions | null {
	const { names, present, onnew } = known;
	// The brackets of a virtual posting stay.
	const isVirtual = /^[([]/.test(piece.text);
	const from = isVirtual ? piece.from + 1 : piece.from;
	const text = isVirtual ? piece.text.slice(1).replace(/[)\]]$/, '') : piece.text;
	const inside = { from, to: from + text.length, text };
	const gap = isVirtual ? undefined : '  ';
	const { wanted } = place;
	const own: Choice[] = [...names.accounts]
		.filter(([id, { isClosed }]) => !isClosed && !(wanted && present.includes(id)))
		.map(([id, { title, bank }]) => ({ name: title, text: id, detail: id, gap, also: bank ?? '' }));
	const categories: Choice[] = names.categories.map((id) => ({
		name: nameOf(id, names),
		text: id,
		detail: id,
		gap
	}));
	const choices =
		wanted === 'another account'
			? own
			: wanted === 'category'
				? [...categories, ...own]
				: [...own, ...categories];
	const found = offer(inside, place, choices, text);
	const typed = queryAt(inside, place);
	const name = wanted === 'another account' ? null : newCategory(typed, names, !found);
	if (name === null) {
		return found;
	}
	const added = { name: `New category ${name}`, text: name, gap, onpick: () => onnew(name) };
	return { from, to: inside.to, options: [...(found?.options ?? []), added] };
}

const queryAt = ({ from }: Piece, { line, at }: Place) =>
	line.slice(from, Math.max(from, at)).trim();

/** The choices with every word that's typed, or null if there's nothing to choose. */
function offer(piece: Piece, place: Place, choices: Choice[], now: string): Suggestions | null {
	const query = queryAt(piece, place).replace(/^"/, '').toLowerCase();
	if (!query && !place.isAsked) {
		return null;
	}
	const words = query.split(/[\s:]+/).filter(Boolean);
	const found = choices
		.map((choice) => ({ choice, rank: rankOf(choice, query, words) }))
		.filter(({ rank }) => rank !== null)
		.sort((a, b) => (a.rank ?? 0) - (b.rank ?? 0))
		.map(({ choice }) => choice);
	const isDone = found.length === 1 && found[0]?.text.trim() === now;
	if (found.length === 0 || (isDone && !place.isAsked)) {
		return null;
	}
	const { from, to } = piece;
	return { from, to: Math.max(to, place.at), options: found };
}

/** How well it fits what's typed, the best being 0, or null if it doesn't. */
function rankOf({ name, text, also = '' }: Choice, query: string, words: string[]): number | null {
	const called = name.toLowerCase();
	const all = `${called} ${text.toLowerCase()} ${also.toLowerCase()}`;
	if (!words.every((word) => all.includes(word))) {
		return null;
	}
	if (called === query || text.toLowerCase() === query) {
		return 0;
	}
	if (called.startsWith(query) || called.split(': ').at(-1)?.startsWith(query)) {
		return 1;
	}
	return words.every((word) => all.split(/[\s:]+/).some((part) => part.startsWith(word))) ? 2 : 3;
}

/**
 * The category that someone may want to add. Without `Expenses` or `Income` before it, that's only
 * when nothing else fits, because then it's likely the start of a name in the books.
 */
function newCategory(typed: string, names: Names, isUnknown: boolean): string | null {
	const parts = typed.split(':').map((part) => part.trim());
	const root = ['Expenses', 'Income'].find((one) => one.toLowerCase() === parts[0]?.toLowerCase());
	const isElsewhere =
		/^(?:assets|liabilities|equity)(?:$|:)/i.test(typed) || /[;()[\]]/.test(typed);
	if (isElsewhere || parts.some((part) => part === '') || (root ? parts.length < 2 : !isUnknown)) {
		return null;
	}
	const wanted = [root ?? 'Expenses', ...(root ? parts.slice(1) : parts)];
	const known = names.categories.filter(isCategory);
	// The categories above it are written as they are in the books.
	const name = wanted.reduce((above, part) => {
		const path = `${above}:${part}`.toLowerCase();
		const same = known.find((id) => `${id}:`.toLowerCase().startsWith(`${path}:`));
		return same?.slice(0, path.length) ?? `${above}:${part}`;
	});
	return known.includes(name) ? null : name;
}
