/**
 * Where the parts of a line are, for the colors, the suggestions and the buttons. What they mean is
 * for hledger to say.
 */

export interface Piece {
	from: number;
	to: number;
	text: string;
}

type Part = 'date' | 'mark' | 'code' | 'payee' | 'note' | 'account' | 'amount' | 'comment';

/** Without the spaces around them. The payee and the amount can be empty, where they would go. */
export type Pieces = Partial<Record<Part, Piece>>;

const HEADER =
	/^(?<date>\S+)(?:\s+(?<mark>[*!]))?(?:\s*(?<code>\([^)]*\)))?\s*(?<payee>[^|;]*?)\s*(?:\|\s*(?<note>[^;]*?)\s*)?(?<comment>;.*)?$/d;
// An account's name goes on until two spaces, so a semicolon after a single one belongs to it.
const POSTING =
	/^\s+(?:(?<mark>[*!])\s*)?(?<account>[^\s;](?:\S| (?=\S))*)?(?:(?:\s{2,}|\t)(?<amount>[^;]*?))?\s*(?<comment>;.*)?$/d;

/** The parts of a line, which is the first one of its transaction or another one, from 1. */
export function readLine(line: string, number: number): Pieces {
	const isHeader = number === 1 && /^\S/.test(line);
	const found = (isHeader ? HEADER : POSTING).exec(line);
	const pieces: Pieces = {};
	for (const [part, place] of Object.entries(found?.indices?.groups ?? {})) {
		if (place) {
			const [from, to] = place;
			pieces[part as Part] = { from, to, text: line.slice(from, to) };
		}
	}
	return pieces;
}

/** Every account in a text, without the brackets of a virtual posting. */
export function accountsIn(text: string): string[] {
	const lines = text.split('\n').slice(1);
	return lines.flatMap(
		(line) => readLine(line, 2).account?.text.replace(/^[([]|[)\]]$/g, '') ?? []
	);
}

/** An asset as it's written in an amount. */
export const writeAsset = (symbol: string) =>
	/^[\p{L}\p{Sc}]+$/u.test(symbol) ? symbol : `"${symbol}"`;

export const isOwn = (account: string) => /^(?:Assets|Liabilities):/.test(account);
export const isCategory = (account: string) => /^(?:Income|Expenses):/.test(account);
