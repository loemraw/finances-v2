import { api, reasonFor, unwrap, type Schemas } from '$lib/api/client';
import { loadBook, loadProblem, type Fetch } from '$lib/books/book';
import { loadAccounts, type Account, type Kind } from '../accounts/data';

export type Connection = Schemas['ConnectionOut'];
export type BankAccount = Schemas['BankAccountOut'];
export type Problem = Schemas['ProblemOut'];
export type SyncResult = Schemas['SyncOut'];

export interface Banks {
	connections: Connection[];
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
		const [{ connections }, { accounts }, { banks, problem }] = await Promise.all([
			unwrap(api.GET('/api/connections', { fetch })),
			loadAccounts(fetch),
			loadBook(fetch)
		]);
		return { state: 'ready', problem, connections, accounts, banks };
	} catch (err) {
		return { state: 'failed', problem: await loadProblem(fetch), reason: reasonFor(err) };
	}
}

/** What a sync did, "1 new transaction, 3 balances". */
export function describeSync({ added, moves, balances }: SyncResult): string {
	const parts = [
		[added, 'new transaction'],
		[moves, 'move'],
		[balances, 'balance']
	] as const;
	const text = parts
		.filter(([count]) => count > 0)
		.map(([count, what]) => `${count} ${what}${count === 1 ? '' : 's'}`)
		.join(', ');
	return text || 'Nothing new';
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
