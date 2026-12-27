import { api, reasonFor, unwrap, type Schemas } from '$lib/api/client';
import { loadBook, loadProblem, type Fetch } from '$lib/books/book';
import { loadAccounts, type Account, type Kind } from '../accounts/data';

export type Connection = Schemas['ConnectionOut'];
export type BankAccount = Schemas['BankAccountOut'];
export type Problem = Schemas['ProblemOut'];

/** What something that was done led to. */
export interface Result {
	/** The connection it's about, or null if it's about the page. */
	at: string | null;
	text: string;
	/** The part of the text that leads to what's new, at its start. */
	fresh?: string;
	failed?: boolean;
}

export type Said = Pick<Result, 'text' | 'fresh'>;

export interface Banks {
	connections: Connection[];
	plaid: Schemas['PlaidOut'];
	/** Every account in the books. */
	accounts: Account[];
	/** The banks that accounts are at already. */
	banks: string[];
}

export type BanksPage = { problem: string | null } & (
	({ state: 'ready' } & Banks) | { state: 'failed'; reason: string }
);

export async function loadBanksPage(fetch?: Fetch): Promise<BanksPage> {
	try {
		const [{ connections, plaid }, { accounts }, { banks, problem }] = await Promise.all([
			unwrap(api.GET('/api/connections', { fetch })),
			loadAccounts(fetch),
			loadBook(fetch)
		]);
		return { state: 'ready', problem, connections, plaid, accounts, banks };
	} catch (err) {
		return { state: 'failed', problem: await loadProblem(fetch), reason: reasonFor(err) };
	}
}

const count = (number: number, what: string) => `${number} ${what}${number === 1 ? '' : 's'}`;

/**
 * What the last sync did, "1 new transaction, 3 balances", if there was one since `before`. Null
 * if the connection says why it didn't work.
 */
export function describeSync(before: Connection, now: Connection): Said | null {
	const last = now.last_sync;
	if (!last || now.synced === before.synced) {
		return null;
	}
	const parts: [number, string][] = [
		[last.added, 'new transaction'],
		[last.moves, 'move'],
		[last.balances, 'balance']
	];
	const found = parts.filter(([number]) => number > 0).map((part) => count(...part));
	const text = found.join(', ') || 'Nothing new';
	return {
		text:
			last.left_out > 0 ? `${text}. ${count(last.left_out, 'account')} couldn't be updated.` : text,
		...(last.added > 0 ? { fresh: found[0] } : {})
	};
}

/** The same for a sync that was to bring accounts in. Those that didn't come in say why. */
export function describeBringingIn(
	before: Connection,
	{ added, moves, balances, connection }: Schemas['SyncOut'],
	{ accounts }: Schemas['BankAccountsIn']
): Said | null {
	const isIn = connection.accounts.some(
		(at) => at.account !== null && accounts.some(({ id }) => id === at.id)
	);
	return isIn || added + moves + balances > 0
		? describeSync(before, connection)
		: { text: 'Nothing was brought in.' };
}

/** What came of someone's visit to Plaid's page. */
export function describeVisit(before: Connection | undefined, now: Connection): string {
	if (before) {
		if (now.problem) {
			return "You're done at Plaid.";
		}
		return before.problem?.needs_login
			? `${now.name} works again.`
			: `The accounts at ${now.name} are up to date.`;
	}
	const isLeft = now.accounts.some((at) => at.account === null);
	return `${now.name} is connected.${isLeft ? ' Choose what to bring in.' : ''}`;
}

/** A name as an account or a bank can have it here, without ®, ™ and broken characters. */
export function withoutMarks(text: string, marks: RegExp): string {
	return text
		.replace(/[®™\uFFFD]/g, '')
		.replace(marks, ' ')
		.replace(/\s+/g, ' ')
		.trim();
}

/** The name without the last digits, which some banks put at its end and others say apart. */
function split(at: BankAccount): { name: string; last4: string } {
	const name = withoutMarks(at.name, /[:;]/g);
	const [, start, last4] = /^(.+?) ?\((\d{4})\)$/.exec(name) ?? [];
	return { name: start ?? name, last4: at.last4 ?? last4 ?? '' };
}

function hasTwin(at: BankAccount, listed: BankAccount[]): boolean {
	const name = split(at).name.toLowerCase();
	return listed.some(
		(other) =>
			other.id !== at.id && other.bank === at.bank && split(other).name.toLowerCase() === name
	);
}

/**
 * What to call a bank's account here, and its last digits. Two of a bank can't have the same name,
 * so the digits go into it then. `listed` is all that the bank has.
 */
export function nameOf(at: BankAccount, listed: BankAccount[]): { name: string; last4: string } {
	const { name, last4 } = split(at);
	return last4 && hasTwin(at, listed) ? { name: `${name} (${last4})`, last4: '' } : { name, last4 };
}

/** The name as the bank gives it, with its last digits if another one has the same. */
export function nameAtBank(at: BankAccount, listed: BankAccount[]): string {
	return hasTwin(at, listed) ? nameOf(at, listed).name : at.name;
}

interface Named {
	name: string;
	bank: string | null;
}

/** What to call each account in a list: its name, and its bank if another has the same name. */
export function tellApart<T extends Named>(accounts: T[]): Map<T, string> {
	const counts = new Map<string, number>();
	for (const { name } of accounts) {
		counts.set(name, (counts.get(name) ?? 0) + 1);
	}
	return new Map(
		accounts.map((account) => {
			const { name, bank } = account;
			return [account, bank && (counts.get(name) ?? 0) > 1 ? `${name} at ${bank}` : name];
		})
	);
}

/** Banks differ in what a positive balance of a debt means, so someone has to say. */
export function needsOwed(kind: Kind | '', balance: string): boolean {
	const isDebt = kind === 'credit_card' || kind === 'loan';
	return isDebt && balance !== '0' && !balance.startsWith('-');
}

/**
 * What was said about a positive balance of a card or a loan, or nothing yet. Null if the bank
 * doesn't give one, so that there's nothing to say.
 */
export function owedAnswer({ balance, owed, asks_owed }: BankAccount): '' | 'yes' | 'no' | null {
	if (asks_owed) {
		return '';
	}
	const quantity = balance?.quantity ?? '0';
	if (owed === null || quantity === '0') {
		return null;
	}
	// The balance is shown as it is in the books, so it's turned around already if it's owed.
	const isPositiveThere = quantity.startsWith('-') === owed;
	return isPositiveThere ? (owed ? 'yes' : 'no') : null;
}

/**
 * Whether an account can be brought in. A bank can make a currency up, named by a web address, or
 * give a balance that can't be read.
 */
export function canBeHere({ balance }: BankAccount): boolean {
	return balance !== null && balance.asset !== '' && !balance.asset.includes('://');
}
