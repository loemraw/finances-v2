import { reasonFor } from '$lib/api/client';
import {
	banksOf,
	isZero,
	loadAccount,
	loadAccounts,
	loadAssets,
	loadPrices,
	loadSnapshots,
	loadValuation,
	type Account,
	type AccountValuation,
	type Asset,
	type Fetch,
	type Holding,
	type Snapshot,
	type Valuation
} from './data';

/**
 * What each page shows. Its `load` gets this before the page appears, and the page gets it again
 * to refresh. A failure is part of the result, so that the page can show it.
 */
type Ready<T> = { state: 'ready' } & T;
type Failed = { state: 'failed'; reason: string };
type NeedsCurrency = { state: 'needs-currency' };
type NotFound = { state: 'not-found' };

export type ListPage =
	Ready<{ currency: Asset; accounts: Account[]; valuation: Valuation }> | NeedsCurrency | Failed;
export type NewPage = Ready<{ banks: string[] }> | NeedsCurrency | Failed;
export type EditPage = Ready<{ account: Account; banks: string[] }> | NotFound | Failed;
export type AccountPage = Ready<AccountData> | NeedsCurrency | NotFound | Failed;

export interface AccountData {
	account: Account;
	valuation: AccountValuation | undefined;
	currency: Asset;
	assets: Asset[];
	prices: Map<number, string>;
	/** Of one holding, or null if the account has none. */
	history: HoldingHistory | null;
}

export interface HoldingHistory {
	holdingId: number;
	/** Null if they couldn't be loaded. */
	snapshots: Snapshot[] | null;
	problem: string | null;
}

async function orFailure<T>(read: () => Promise<T | Failed>): Promise<T | Failed> {
	try {
		return await read();
	} catch (err) {
		return { state: 'failed', reason: reasonFor(err) };
	}
}

export function loadListPage(fetch?: Fetch): Promise<ListPage> {
	return orFailure<ListPage>(async () => {
		const [{ currency }, accounts] = await Promise.all([loadAssets(fetch), loadAccounts(fetch)]);
		return currency === null
			? { state: 'needs-currency' }
			: { state: 'ready', currency, accounts, valuation: await loadValuation(fetch) };
	});
}

export function loadNewPage(fetch?: Fetch): Promise<NewPage> {
	return orFailure<NewPage>(async () => {
		const [{ currency }, accounts] = await Promise.all([loadAssets(fetch), loadAccounts(fetch)]);
		return currency === null
			? { state: 'needs-currency' }
			: { state: 'ready', banks: banksOf(accounts) };
	});
}

export function loadEditPage(id: number | null, fetch?: Fetch): Promise<EditPage> {
	return orFailure<EditPage>(async () => {
		if (id === null) {
			return { state: 'not-found' };
		}
		const [account, accounts] = await Promise.all([loadAccount(id, fetch), loadAccounts(fetch)]);
		return account === null
			? { state: 'not-found' }
			: { state: 'ready', account, banks: banksOf([...accounts, account]) };
	});
}

/** With the history of the given holding, or of the last updated one if that can't be changed. */
export function loadAccountPage(
	id: number | null,
	holdingId: number | null,
	fetch?: Fetch
): Promise<AccountPage> {
	return orFailure<AccountPage>(async () => {
		const [{ assets, currency }, account] = await Promise.all([
			loadAssets(fetch),
			id === null ? null : loadAccount(id, fetch)
		]);
		if (currency === null) {
			return { state: 'needs-currency' };
		}
		if (account === null) {
			return { state: 'not-found' };
		}
		const asked =
			account.status === 'active' ? account.holdings.find((h) => h.id === holdingId) : undefined;
		const shown = asked ?? lastUpdated(account.holdings);
		const [valuation, prices, history] = await Promise.all([
			loadValuation(fetch),
			loadPrices(fetch),
			shown ? loadHistory(account.id, shown.id, fetch) : null
		]);
		return {
			state: 'ready',
			account,
			valuation: valuation.accounts.find((v) => v.account_id === account.id),
			currency,
			assets,
			prices,
			history
		};
	});
}

/** A failure is part of the result, because the rest of the page can be shown without it. */
export async function loadHistory(
	accountId: number,
	holdingId: number,
	fetch?: Fetch
): Promise<HoldingHistory> {
	try {
		const snapshots = await loadSnapshots(accountId, holdingId, fetch);
		return { holdingId, snapshots, problem: null };
	} catch (err) {
		return { holdingId, snapshots: null, problem: reasonFor(err) };
	}
}

/** The holding with the newest quantity, and one that isn't empty if several are as new. */
function lastUpdated(holdings: Holding[]): Holding | undefined {
	const emptyLast = [...holdings].sort(
		(a, b) => Number(isZero(a.quantity)) - Number(isZero(b.quantity))
	);
	return emptyLast.reduce<Holding | undefined>(
		(latest, holding) =>
			!latest || (holding.as_of ?? '') > (latest.as_of ?? '') ? holding : latest,
		undefined
	);
}
