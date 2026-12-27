import { api, ApiError, isUnanswered, reasonFor, unwrap, type Schemas } from '$lib/api/client';
import { loadBook, loadProblem, type Fetch } from '$lib/books/book';
import { searchAddress } from '$lib/navigation';
import { loadAccounts, type Account, type Kind } from '../accounts/data';
import { TO_REVIEW } from '../transactions/data';

export type Connection = Schemas['ConnectionOut'];
export type BankAccount = Schemas['BankAccountOut'];
export type Problem = Schemas['ProblemOut'];

/** What something that was done led to. */
export interface Result {
	/** The connection it's about, or null if it's about the page. */
	at: string | null;
	text: string;
	/** Parts of the text that lead somewhere, in their order there. */
	links?: { text: string; href: string }[];
	failed?: boolean;
}

export type Said = Pick<Result, 'text' | 'links' | 'failed'>;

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

const THREE_SECONDS = 3000;
const MOST_FAILURES = 3;

/**
 * Wait until nothing runs at a connection. `isFollowed` is whether something did. Null if the
 * connection is gone or was never reached. Raises if something ran, and then the app is out of reach.
 */
async function follow(id: string): Promise<{ now: Connection; isFollowed: boolean } | null> {
	let isFollowed = false;
	let failures = 0;
	for (;;) {
		try {
			const { connections } = await unwrap(api.GET('/api/connections'));
			const now = connections.find((connection) => connection.id === id);
			if (!now?.syncing) {
				return now ? { now, isFollowed } : null;
			}
			isFollowed = true;
			failures = 0;
		} catch (err) {
			failures += 1;
			if (failures === MOST_FAILURES) {
				if (isFollowed) {
					throw err;
				}
				return null;
			}
		}
		await new Promise((resolve) => setTimeout(resolve, THREE_SECONDS));
	}
}

/**
 * What a connection is like after a sync, which was to bring in the accounts in `asked` if there are
 * any. It can take minutes, and a proxy may give up on the answer before, while the app goes on. The
 * browser may then ask again by itself, which is refused. So both are looked up.
 */
export async function afterSync(
	before: Connection,
	answer: Promise<Schemas['SyncOut']>,
	asked?: string[]
): Promise<Connection> {
	try {
		return (await answer).connection;
	} catch (err) {
		const isRefused = err instanceof ApiError && err.status === 409;
		const found = isRefused || isUnanswered(err) ? await follow(before.id) : null;
		if (found) {
			const { now, isFollowed } = found;
			const isNew = now.last_sync?.at !== before.last_sync?.at;
			const isIn = now.accounts.some((at) => at.account !== null && asked?.includes(at.id));
			// With accounts, it may be refused for another reason, which has to be said.
			if (isRefused ? isFollowed || isIn || (isNew && !asked) : isNew) {
				return now;
			}
		}
		throw err;
	}
}

const count = (number: number, what: string) => `${number} ${what}${number === 1 ? '' : 's'}`;
const toReview = (text: string) => ({ text, href: searchAddress(TO_REVIEW) });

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
		links: last.added > 0 ? found.slice(0, 1).map(toReview) : []
	};
}

/** The same for a sync that was to bring accounts in. Those that didn't come in say why. */
export function describeBringingIn(before: Connection, now: Connection): Said | null {
	const left = new Set(before.accounts.filter((at) => at.account === null).map(({ id }) => id));
	const isIn = now.accounts.some((at) => at.account !== null && left.has(at.id));
	const { added = 0, moves = 0, balances = 0 } = now.last_sync ?? {};
	return isIn || added + moves + balances > 0
		? describeSync(before, now)
		: { text: 'Nothing was brought in.' };
}

/** What's wrong, in short. The rest is said where it is. */
function describeTrouble(problem: Problem | null | undefined): string {
	if (problem?.needs_login) {
		return 'needs you to log in again';
	}
	return problem?.needs_token ? 'needs a new setup token' : "couldn't be synced";
}

/** What syncing several connections did. A connection can have more than one bank. */
export function describeSyncs(before: Connection[], now: Connection[]): Said {
	let total = 0;
	let behind = 0;
	let added = 0;
	const troubles: { text: string; href: string }[] = [];
	for (const connection of now) {
		const known = before.find(({ id }) => id === connection.id);
		if (!known || connection.syncing) {
			continue; // another sync goes on there
		}
		const here = connection.accounts.filter((at) => at.account !== null);
		const banks = [...new Set(here.map(({ bank }) => bank))];
		const href = `#${connection.id}`;
		total += banks.length || 1;
		if (connection.problem || connection.synced === known.synced) {
			behind += banks.length || 1;
			troubles.push({ text: `${connection.name} ${describeTrouble(connection.problem)}.`, href });
			continue;
		}
		added += connection.last_sync?.added ?? 0;
		for (const bank of banks) {
			const problem = here.find((at) => at.bank === bank && at.problem)?.problem;
			if (problem) {
				behind += 1;
				troubles.push({ text: `${bank} ${describeTrouble(problem)}.`, href });
			}
		}
	}
	const synced = behind > 0 ? `${total - behind} of ${count(total, 'bank')}` : count(total, 'bank');
	const found = added > 0 ? [toReview(count(added, 'new transaction'))] : [];
	const news = found[0] ? `${found[0].text}.` : behind > 0 ? '' : 'No new transactions.';
	return {
		text: [`${synced} synced.`, news, ...troubles.map(({ text }) => text)]
			.filter(Boolean)
			.join(' '),
		links: [...found, ...troubles],
		failed: behind > 0
	};
}

/** What to show at an account. If a whole connection has a problem, what's older isn't shown. */
export function problemAt(at: BankAccount, connection: Connection): Problem | null {
	const { problem, synced, last_sync, waiting_for_history } = connection;
	const isOlder = last_sync !== null && last_sync.at !== synced;
	const isSame = problem?.message === at.problem?.message;
	return waiting_for_history || (problem && (isOlder || isSame)) ? null : at.problem;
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
