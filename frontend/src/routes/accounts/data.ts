import { api, unwrap, type Schemas } from '$lib/api/client';

export type Account = Schemas['AccountOut'];
export type Asset = Schemas['AssetOut'];
export type AssetRate = Schemas['AssetRateOut'];
export type Holding = Schemas['HoldingOut'];
export type Snapshot = Schemas['HoldingSnapshotOut'];
export type Valuation = Schemas['AccountsValuationOut'];
export type AccountValuation = Schemas['AccountValuationOut'];
export type HoldingValuation = Schemas['HoldingValuationOut'];

export const BASE_ASSET_KEY = 'base_asset_id';

/** Every asset, and the one money is shown in, or null until one has been chosen. */
export async function loadAssets(): Promise<{ assets: Asset[]; currency: Asset | null }> {
	const [settings, assets] = await Promise.all([
		unwrap(api.GET('/api/settings')),
		unwrap(api.GET('/api/assets'))
	]);
	const id = settings.find((setting) => setting.key === BASE_ASSET_KEY)?.value;
	return { assets, currency: assets.find((asset) => String(asset.id) === id) ?? null };
}

/** Accounts including archived ones, in name order. */
export async function loadAccounts(): Promise<Account[]> {
	const accounts = await unwrap(
		api.GET('/api/accounts', { params: { query: { include_archived: true } } })
	);
	return accounts.sort((a, b) => a.name.localeCompare(b.name) || a.id - b.id);
}

export function loadValuation(): Promise<Valuation> {
	return unwrap(
		api.GET('/api/accounts/valuation', { params: { query: { include_archived: true } } })
	);
}

/** The latest price of each asset that has one. */
export async function loadPrices(): Promise<Map<number, string>> {
	const rates = await unwrap(api.GET('/api/asset-rates/latest'));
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
	total: { is_valuation_complete: boolean },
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

/** The assets an account's value leaves out. */
export function leftOut(account: Account, valuation: AccountValuation): Asset[] {
	const ids = new Set([...valuation.missing_rate_asset_ids, ...valuation.unknown_asset_ids]);
	return account.holdings.map((holding) => holding.asset).filter((asset) => ids.has(asset.id));
}

export const SIDES = [
	{ value: 'own', label: 'I own it' },
	{ value: 'owe', label: 'I owe it' }
];

/** The id in an address, or null if it cannot be one. */
export function parseId(text: string | undefined): number | null {
	const id = /^[1-9]\d*$/.test(text ?? '') ? Number(text) : NaN;
	return Number.isSafeInteger(id) ? id : null;
}

/** A holding's recorded quantities, newest first. */
export function loadSnapshots(
	accountId: number,
	holdingId: number,
	limit: number
): Promise<Snapshot[]> {
	return unwrap(
		api.GET('/api/accounts/{account_id}/holdings/{holding_id}/snapshots', {
			params: { path: { account_id: accountId, holding_id: holdingId }, query: { limit } }
		})
	);
}
