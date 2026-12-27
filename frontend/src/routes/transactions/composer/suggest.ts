import type { Suggestion, Suggestions } from '$lib/ui';
import { nameOf, type Names, type Words } from '../data';
import { insideOf, isCategory, readLine, writeAsset, type Piece } from './lines';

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
	/** What's chosen, if there is something and it's all in this line. */
	chosen: { from: number; to: number } | null;
	wanted: Wanted | null;
	/** "Add a split" made the line, and a split is hardly ever a move. */
	isSplit: boolean;
}

interface Known {
	names: Names;
	words: Words;
	/** The accounts that the text has already. */
	present: string[];
	/** The assets that it has. */
	used: string[];
	/** Take up a category that isn't in the books. */
	onnew: (category: string) => void;
}

interface Choice extends Suggestion {
	/** What it can be found by, besides its name and its text. */
	also?: string;
	/** It comes after all others, however well it fits. */
	isLast?: boolean;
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
		return isIn(amount, place) ? suggestAsset(amount, place, known) : null;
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
	const found = offer(piece, place, choices, piece.text);
	// A new name is as likely as a known one, so Enter keeps what was typed.
	return found && { ...found, marked: null };
}

/** The asset of a number. Without one it isn't an amount, so it's offered as soon as there's one. */
function suggestAsset(amount: Piece, place: Place, { words, used }: Known): Suggestions | null {
	const { line, at, isAsked } = place;
	const [, number = '', space = '', symbol] =
		/(?:^|[\s@=])([-+]?\d[\d.,]*)(\s*)("?[^\s\d"@=;]*)$/.exec(line.slice(amount.from, at)) ?? [];
	if (symbol === undefined) {
		return null;
	}
	const rest = line.slice(at, Math.max(at, amount.to));
	const [after = ''] = (symbol ? /^[^\s\d"@=;]*"?/ : /^\s*"?[^\s\d"@=;]+"?$/).exec(rest) ?? [];
	const isBefore = !symbol && rest.trim() !== '';
	// Someone who changes a number that has an asset, or is in the middle of one, isn't asked.
	if (isBefore ? !(isAsked && after) : !symbol && !space && !isAsked && /[.,]$/.test(number)) {
		return null;
	}
	const from = at - symbol.length;
	const piece = { from, to: at + after.length, text: line.slice(from, at + after.length).trim() };
	const now = piece.text.replace(/"/g, '');
	const isWhole = words.assets.some(({ symbol: name }) => name === now);
	if (isWhole && !isAsked) {
		return null;
	}
	const isUsed = ({ symbol: name }: Words['assets'][number]) => used.includes(name);
	const sorted = words.assets.toSorted((a, b) => Number(isUsed(b)) - Number(isUsed(a)));
	const choices = sorted.map(({ symbol: name, name: detail }) => ({
		name,
		text: `${space ? '' : ' '}${writeAsset(name)}`,
		detail: detail ?? undefined
	}));
	const found = offer(piece, { ...place, isAsked: true }, choices, piece.text);
	if (!found || symbol) {
		return found;
	}
	const marked = now ? found.options.findIndex(({ name }) => name === now) : 0;
	return {
		...found,
		marked: marked < 0 ? null : marked,
		options: found.options.map((option) => ({ ...option, name: `${number} ${option.name}` }))
	};
}

function suggestAccount(piece: Piece, place: Place, known: Known): Suggestions | null {
	const { names, present, onnew } = known;
	const { wanted, isSplit, isAsked, chosen, at } = place;
	const inside = insideOf(piece);
	const { from, to, text } = inside;
	const gap = inside.from > piece.from ? undefined : '  ';
	const isKnown = names.accounts.has(text) || names.categories.includes(text);
	const isAll = chosen ? chosen.from === from && chosen.to === to : isKnown && at >= from;
	/** Someone looks at what else there is, so all of them are shown. */
	const isLooking = isAsked && !wanted && text !== '' && isAll;
	const own: Choice[] = [...names.accounts]
		.filter(
			([id, { isClosed }]) =>
				(isLooking && id === text) || (!isClosed && !(wanted && present.includes(id)))
		)
		.map(([id, { title, bank }]) => ({
			name: title,
			text: id,
			detail: id,
			gap,
			also: bank ?? '',
			isLast: isSplit
		}));
	const categories: Choice[] = names.categories.map((id) => ({
		name: nameOf(id, names),
		text: id,
		detail: id,
		gap
	}));
	const choices =
		wanted === 'another account'
			? own
			: isSplit
				? [...categories, ...own]
				: [...own, ...categories];
	if (isLooking) {
		const marked = choices.findIndex((choice) => choice.text === text);
		return choices.length > 0
			? { from, to, options: choices, marked: marked < 0 ? null : marked }
			: null;
	}
	const found = offer(inside, place, choices, text);
	// It replaces the whole name, also when someone is in the middle of it.
	const typed = place.line.slice(from, Math.max(to, at)).trim();
	const name =
		wanted === 'another account' || endsInAmount(typed, known)
			? null
			: newCategory(typed, names, !found);
	if (name === null) {
		return found;
	}
	const added = { name: `New category ${name}`, text: name, gap, onpick: () => onnew(name) };
	return {
		from,
		to: Math.max(to, at),
		options: [...(found?.options ?? []), added],
		marked: found?.marked ?? null
	};
}

/** With a single space, hledger takes an amount for a part of the name. */
function endsInAmount(typed: string, { words }: Known): boolean {
	const [, before = '', after = ''] =
		/\s[-+]?([^\s\d.,+-]*)[-+]?\d[\d.,]*\s*(\S*)$/.exec(typed) ?? [];
	const symbol = (before || after).replace(/"/g, '');
	return words.assets.some((asset) => asset.symbol === symbol) || /^\p{Sc}$/u.test(symbol);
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
		.sort(
			(a, b) =>
				Number(a.choice.isLast ?? false) - Number(b.choice.isLast ?? false) ||
				(a.rank ?? 0) - (b.rank ?? 0)
		)
		.map(({ choice }) => choice);
	const isDone = found.length === 1 && found[0]?.text.trim() === now;
	if (found.length === 0 || (isDone && !place.isAsked)) {
		return null;
	}
	const { from, to } = piece;
	return { from, to: Math.max(to, place.at), options: found, marked: 0 };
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
