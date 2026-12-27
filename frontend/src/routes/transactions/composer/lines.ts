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

/** The account of a posting without the brackets of a virtual one, which stay. */
export function insideOf({ from, to, text }: Piece): Piece {
	const isVirtual = /^[([]/.test(text);
	const inside = isVirtual ? text.slice(1).replace(/[)\]]$/, '') : text;
	return isVirtual
		? { from: from + 1, to: from + 1 + inside.length, text: inside }
		: { from, to, text };
}

/**
 * What someone means who double-clicks: a payee, an account, or a number. Its sign stays, so that
 * typing another number doesn't make a refund of a purchase.
 */
export function wholeAt(line: string, number: number, at: number): Piece | null {
	const { payee, account, amount } = readLine(line, number);
	const numbers = [...(amount?.text.matchAll(/"[^"]*"|\d[\d.,]*/g) ?? [])]
		.filter(([text]) => !text.startsWith('"'))
		.map(({ index, 0: text }) => {
			const from = (amount?.from ?? 0) + index;
			return { from, to: from + text.length, text };
		});
	return (
		[payee, account && insideOf(account), ...numbers].find(
			(piece) => piece !== undefined && at >= piece.from && at < piece.to
		) ?? null
	);
}

/** The assets that are written in a text, each once. */
export function assetsIn(text: string): string[] {
	const amounts = text
		.split('\n')
		.slice(1)
		.map((line) => readLine(line, 2).amount?.text ?? '');
	const found = amounts.flatMap((amount) => [
		...amount.matchAll(/"([^"]+)"|\d\s*([^\s\d"@=;{}*.,+-]+)|([^\s\d"@=;{}*.,+-]+)\s*[-+]?\d/g)
	]);
	return [
		...new Set(found.flatMap(([, quoted, after, before]) => quoted ?? after ?? before ?? []))
	];
}

/** An asset as it's written in an amount. */
export const writeAsset = (symbol: string) =>
	/^[\p{L}\p{Sc}]+$/u.test(symbol) ? symbol : `"${symbol}"`;

export const isOwn = (account: string) => /^(?:Assets|Liabilities):/.test(account);
export const isCategory = (account: string) => /^(?:Income|Expenses):/.test(account);
