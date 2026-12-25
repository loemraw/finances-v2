import { api, ApiError, unwrap, type Schemas } from '$lib/api/client';

export type Account = Schemas['AccountOut'];
export type Asset = Schemas['AssetOut'];
export type AssetRate = Schemas['AssetRateOut'];
export type Holding = Schemas['HoldingOut'];
export type Snapshot = Schemas['HoldingSnapshotOut'];
export type Valuation = Schemas['AccountsValuationOut'];
export type AccountValuation = Schemas['AccountValuationOut'];
/** What the totals of net worth, a bank and an account have in common. */
export type Total = Pick<
	Valuation,
	'valued_total' | 'is_valuation_complete' | 'missing_rate_asset_ids' | 'unknown_asset_ids'
>;
export type HoldingValuation = Schemas['HoldingValuationOut'];

/** The `fetch` of a `load` function. Without one, the API client's own is used. */
export type Fetch = typeof globalThis.fetch;

export const BASE_ASSET_KEY = 'base_asset_id';

/** Every asset, and the one money is shown in, or null until one has been chosen. */
export async function loadAssets(
	fetch?: Fetch
): Promise<{ assets: Asset[]; currency: Asset | null }> {
	const [settings, assets] = await Promise.all([
		unwrap(api.GET('/api/settings', { fetch })),
		unwrap(api.GET('/api/assets', { fetch }))
	]);
	const id = settings.find((setting) => setting.key === BASE_ASSET_KEY)?.value;
	return { assets, currency: assets.find((asset) => String(asset.id) === id) ?? null };
}

/** Accounts including archived ones, in name order. */
export async function loadAccounts(fetch?: Fetch): Promise<Account[]> {
	const accounts = await unwrap(
		api.GET('/api/accounts', { params: { query: { include_archived: true } }, fetch })
	);
	return accounts.sort((a, b) => a.name.localeCompare(b.name) || a.id - b.id);
}

/** An account, or null if there isn't one with this id. */
export async function loadAccount(id: number, fetch?: Fetch): Promise<Account | null> {
	try {
		return await unwrap(
			api.GET('/api/accounts/{account_id}', { params: { path: { account_id: id } }, fetch })
		);
	} catch (err) {
		if (err instanceof ApiError && err.status === 404) {
			return null;
		}
		throw err;
	}
}

/** The banks the accounts are at, in alphabetical order. */
export function banksOf(accounts: Account[]): string[] {
	const names = new Set(accounts.flatMap((account) => account.institution_name ?? []));
	return [...names].sort((a, b) => a.localeCompare(b));
}

export function loadValuation(fetch?: Fetch): Promise<Valuation> {
	return unwrap(
		api.GET('/api/accounts/valuation', { params: { query: { include_archived: true } }, fetch })
	);
}

/** The latest price of each asset that has one. */
export async function loadPrices(fetch?: Fetch): Promise<Map<number, string>> {
	const rates = await unwrap(api.GET('/api/asset-rates/latest', { fetch }));
	return new Map(rates.flatMap((r) => (r.rate === null ? [] : [[r.asset_id, r.rate] as const])));
}

export interface CreatedAsset {
	id: number;
	name: string;
	symbol: string | null;
}

/** Create an asset, or correct the one an earlier, unfinished save created. */
export async function saveAsset(
	created: CreatedAsset | null,
	name: string,
	symbol: string | null
): Promise<CreatedAsset> {
	if (created === null) {
		const { id } = await unwrap(
			api.POST('/api/assets', { body: { name, symbol, reason: 'Create asset' } })
		);
		return { id, name, symbol };
	}
	if (created.name !== name || created.symbol !== symbol) {
		await unwrap(
			api.PATCH('/api/assets/{asset_id}', {
				params: { path: { asset_id: created.id } },
				body: { name, symbol, reason: 'Update asset' }
			})
		);
	}
	return { id: created.id, name, symbol };
}

/** The short name of an asset, as its buttons and pickers show it. */
export function shortName(asset: Asset): string {
	return asset.symbol ?? asset.name;
}

export function isZero(quantity: string): boolean {
	return quantity === '0';
}

/** Whether something is left out and nothing else is there, so that no total can be shown. */
export function hasNoPrice(
	total: Total,
	parts: { account: Account; valuation: AccountValuation | undefined }[]
): boolean {
	return (
		!total.is_valuation_complete &&
		!parts.some(({ account, valuation }) =>
			account.holdings.some(
				(holding) =>
					!isZero(holding.quantity) &&
					valuation?.holdings.some((v) => v.holding_id === holding.id && v.value !== null)
			)
		)
	);
}

/** For the main currency. Nothing but the sign says that money is owed. */
export const SIGN_HINT = 'Use a minus sign for money you owe.';

/** The most characters the backend accepts. */
export const MAX_LENGTH = { name: 120, mask: 16, notes: 2000, note: 500, ticker: 32 };

/** The names of the assets that the total of one or more accounts leaves out. */
export function leftOut(total: Total, accounts: Account[]): string[] {
	return namesOf([...total.missing_rate_asset_ids, ...total.unknown_asset_ids], accounts);
}

/** The names of those of the assets that the accounts hold. */
export function namesOf(assetIds: number[], accounts: Account[]): string[] {
	const ids = new Set(assetIds);
	const names = new Map(
		accounts
			.flatMap((account) => account.holdings.map((holding) => holding.asset))
			.filter((asset) => ids.has(asset.id))
			.map((asset) => [asset.id, asset.name])
	);
	return [...names.values()];
}

/** The id in an address, or null if it cannot be one. */
export function parseId(text: string | null | undefined): number | null {
	const id = /^[1-9]\d*$/.test(text ?? '') ? Number(text) : NaN;
	return Number.isSafeInteger(id) ? id : null;
}

/** The most entries that a holding's history shows. */
export const HISTORY_LIMIT = 100;

/** A holding's recorded quantities, newest first. */
export function loadSnapshots(
	accountId: number,
	holdingId: number,
	fetch?: Fetch
): Promise<Snapshot[]> {
	return unwrap(
		api.GET('/api/accounts/{account_id}/holdings/{holding_id}/snapshots', {
			params: {
				path: { account_id: accountId, holding_id: holdingId },
				query: { limit: HISTORY_LIMIT }
			},
			fetch
		})
	);
}
