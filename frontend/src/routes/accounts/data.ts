import { api, ApiError, unwrap, type Schemas } from '$lib/api/client';
import type { Asset, Fetch } from '$lib/books/book';

export type Accounts = Schemas['AccountsOut'];
export type Account = Schemas['AccountOut'];
export type Holding = Schemas['HoldingOut'];
export type Total = Schemas['TotalOut'];
export type Register = Schemas['RegisterOut'];
export type RegisterEntry = Schemas['RegisterEntryOut'];
export type HoldingUpdate = Schemas['HoldingUpdateIn'];
export type BankSays = Schemas['BankSaysOut'];
export type Kind = Schemas['Kind'];

export const KINDS: { value: Kind; label: string }[] = [
	{ value: 'checking', label: 'Checking' },
	{ value: 'savings', label: 'Savings' },
	{ value: 'credit_card', label: 'Credit card' },
	{ value: 'loan', label: 'Loan' },
	{ value: 'investments', label: 'Investments' },
	{ value: 'other', label: 'Something else' }
];

/** Every account, archived ones included, and what they add up to. */
export function loadAccounts(fetch?: Fetch): Promise<Accounts> {
	return unwrap(api.GET('/api/accounts', { fetch }));
}

/** An account, or null if there isn't one with this id. */
export async function loadAccount(id: string, fetch?: Fetch): Promise<Account | null> {
	try {
		return await unwrap(api.GET('/api/account', { params: { query: { id } }, fetch }));
	} catch (err) {
		if (err instanceof ApiError && err.status === 404) {
			return null;
		}
		throw err;
	}
}

/** What happened to one asset in an account, newest first, from the entry after `before` on. */
export function loadRegister(
	id: string,
	asset: string,
	before?: string,
	fetch?: Fetch
): Promise<Register> {
	return unwrap(
		api.GET('/api/account/register', { params: { query: { id, asset, before } }, fetch })
	);
}

/** Record what an account holds of something, what one is worth, or both. */
export function saveUpdate(id: string, body: HoldingUpdate): Promise<Schemas['HoldingUpdateOut']> {
	return unwrap(api.POST('/api/account/updates', { params: { query: { id } }, body }));
}

/** What people call an asset: its longer name if it has one. */
export function assetName(symbol: string, assets: Asset[]): string {
	return assets.find((asset) => asset.symbol === symbol)?.name ?? symbol;
}

export function isZero(quantity: string): boolean {
	return quantity === '0';
}

/** For whatever money is counted in. Nothing but the sign says that it is owed. */
export const SIGN_HINT = 'Use a minus sign for money you owe.';

/** The most characters the backend accepts. */
export const MAX_LENGTH = { name: 120, last4: 16, note: 500, symbol: 32 };
