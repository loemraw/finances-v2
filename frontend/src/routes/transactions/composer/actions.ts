import type { Edit } from '$lib/ui';
import type { Names, Reading } from '../data';
import { isOwn, readLine, writeAsset, type Piece } from './lines';
import type { Wanted } from './suggest';

/**
 * What the buttons do to a text. Each goes by the lines that hledger found the parts on, and only
 * ever leaves an amount out or copies it: what's left over is for hledger to work out.
 */
export interface Action {
	id: 'split' | 'move' | 'mark' | 'note';
	name: string;
	edit: Edit;
	/** What to suggest where the cursor is then. */
	wanted?: Wanted;
}

/** Those that make sense for the text, which is the one that hledger read. */
export function actionsFor(text: string, reading: Reading, names: Names): Action[] {
	const lines = placeLines(text);
	const parts = placeParts(lines, reading);
	return [
		addSplit(text, parts),
		makeMove(parts, names),
		setMark(text, reading),
		addNote(text)
	].filter((action) => action !== null);
}

interface Line {
	/** Where it starts in the text. */
	start: number;
	text: string;
}

interface Placed {
	account: string;
	quantity: string;
	asset: string;
	isRest: boolean;
	/** Both by their place in the text. The amount is empty or missing if it was left out. */
	name: Piece;
	amount: Piece | undefined;
	indent: string;
}

function placeLines(text: string): Line[] {
	let start = 0;
	return text.split('\n').map((line) => {
		const placed = { start, text: line };
		start += line.length + 1;
		return placed;
	});
}

/** The parts, or none if one of them is something that a button shouldn't touch. */
function placeParts(lines: Line[], { parts }: Reading): Placed[] {
	const placed = parts.flatMap((part): Placed[] => {
		const line = lines[part.line - 1];
		const { account: name, amount } = line && part.line > 1 ? readLine(line.text, 2) : {};
		const [only, ...others] = part.amounts;
		const isVirtual = /^[([]/.test(name?.text ?? '');
		if (!line || !name || !only || others.length > 0 || isVirtual) {
			return [];
		}
		const move = ({ from, to, text }: Piece) => ({
			from: from + line.start,
			to: to + line.start,
			text
		});
		return [
			{
				account: part.account,
				...only,
				isRest: part.is_rest,
				name: move(name),
				amount: amount && move(amount),
				indent: /^\s*/.exec(line.text)?.[0] ?? ''
			}
		];
	});
	return placed.length === parts.length ? placed : [];
}

/** Another line, for which the last category gives up its amount. Without one, a loan does. */
function addSplit(text: string, parts: Placed[]): Action | null {
	const others = parts.filter(({ account }) => !isOwn(account));
	const receiving = parts.filter(({ quantity }) => !quantity.startsWith('-'));
	const giver = (others.length > 0 ? others : receiving).at(-1);
	if (!giver || parts.length < 2 || parts.some(({ asset }) => asset !== parts[0]?.asset)) {
		return null;
	}
	const changes: Edit['changes'] = [];
	if (!giver.isRest) {
		const amount = giver.amount;
		// One with a cost, or with what the account should hold after it, says more than an amount.
		if (!amount || !/^[^@={*]+$/.test(amount.text)) {
			return null;
		}
		const rest = parts.find(({ isRest }) => isRest);
		if (rest) {
			// Only one can take what's left over, so the amount of the other one is written out.
			const written = parts.length === 2 ? turnAround(amount.text) : writeOut(rest, giver, amount);
			if (written === null) {
				return null;
			}
			changes.push({ from: rest.name.to, insert: `    ${written}` });
		}
		changes.push({ from: giver.name.to, to: amount.to, insert: '' });
	}
	const end = text.trimEnd().length;
	changes.push({ from: end, to: text.length, insert: `\n${giver.indent}` });
	return { id: 'split', name: 'Add a split', edit: { changes, cursor: 'end' }, wanted: 'category' };
}

/** The amount with the other sign, written in the same way. */
function turnAround(amount: string): string {
	// The first number, and not a hyphen in the name of an asset, such as in `5 "BRK-B"`.
	const [, before = '', sign = '', after = ''] =
		/^((?:"[^"]*"|[^\d"+-])*)([+-]?)(.*)$/s.exec(amount) ?? [];
	return sign === '-' ? before + after : `-${before}${after}`;
}

/** What hledger worked out for a part, unless the books write their numbers in another way. */
function writeOut(rest: Placed, giver: Placed, amount: Piece): string | null {
	const isSameWay = amount.text.replace(/[^\d.-]/g, '') === giver.quantity;
	return isSameWay ? `${rest.quantity} ${writeAsset(rest.asset)}` : null;
}

/** Chooses the category, for another account to take its place. */
function makeMove(parts: Placed[], names: Names): Action | null {
	const other = parts.find(({ account }) => !isOwn(account));
	const present = parts.map(({ account }) => account);
	const hasAnother = [...names.accounts].some(
		([id, own]) => !own.isClosed && !present.includes(id)
	);
	if (!other || parts.length !== 2 || !parts.some(({ account }) => isOwn(account)) || !hasAnother) {
		return null;
	}
	const { from, to } = other.name;
	const edit: Edit = { changes: [], cursor: { from, to } };
	return { id: 'move', name: "It's a move", edit, wanted: 'another account' };
}

function setMark(text: string, { review }: Reading): Action | null {
	const [, date, gap = '', mark = ''] = /^([\d./=-]+)(\s*)([*!]?)/.exec(text) ?? [];
	if (!date) {
		return null;
	}
	const isReviewed = review === 'reviewed';
	const insert = isReviewed ? '!' : '*';
	const at = (date + gap).length;
	const change = mark
		? { from: at, to: at + 1, insert }
		: { from: date.length, insert: ` ${insert}` };
	const name = isReviewed ? 'Mark to review' : 'Mark as reviewed';
	return { id: 'mark', name, edit: { changes: [change] } };
}

function addNote(text: string): Action | null {
	const { payee, note } = readLine(text.split('\n')[0] ?? '', 1);
	if (!payee || note) {
		return null;
	}
	const insert = payee.text ? ' | ' : '| ';
	const at = payee.to + insert.length;
	const edit: Edit = { changes: [{ from: payee.to, insert }], cursor: { from: at, to: at } };
	return { id: 'note', name: 'Add a note', edit };
}
