/** The main sections, and the way one level up from any page. */

/** The main sections, in the order the main navigation shows them. */
export const MAIN_SECTIONS = [
	{ label: 'Accounts', href: '/accounts' },
	{ label: 'Transactions', href: '/transactions' },
	{ label: 'Budgets', href: '/budgets' },
	{ label: 'What changed', href: '/changes' },
	{ label: 'Cash flow', href: '/cash-flow' },
	{ label: 'History', href: '/history' }
];

/** What a link that goes up to each route says, unless its page knows a better name. */
const PLACE_NAMES: Record<string, string> = {
	'/accounts': 'All accounts',
	'/accounts/[id]': 'Account',
	'/transactions': 'All transactions'
};

/** The page of an account. Its id is a name, which may hold any character. */
export function accountAddress(id: string): string {
	return `/accounts/${encodeURIComponent(id)}`;
}

/** The transactions that a search finds. */
export function searchAddress(q: string): string {
	return q ? `/transactions?${new URLSearchParams({ q })}` : '/transactions';
}

/** The transactions behind a figure, where each says which part of it counted. */
export function figureAddress(q: string, name: string): string {
	return `/transactions?${new URLSearchParams({ q, for: name })}`;
}

/** What changed since the end of a day, in the net worth or in one account. */
export function changesAddress(asked: {
	since?: string | null;
	until?: string | null;
	of?: string | null;
	period?: string | null;
}): string {
	const params = Object.entries(asked).filter((entry): entry is [string, string] => !!entry[1]);
	return params.length > 0 ? `/changes?${new URLSearchParams(params)}` : '/changes';
}

/** The form for a new transaction, which goes back to the search it was opened from. */
export function addAddress(q: string): string {
	return q ? `/transactions/new?${new URLSearchParams({ q })}` : '/transactions/new';
}

/** A name as a pattern for hledger. A double quote can't be written, so any character fits there. */
function literally(name: string): string {
	return name.replace(/[\\^$.|?*+()[\]{}]/g, '\\$&').replaceAll('"', '.');
}

function term(prefix: string, pattern: string): string {
	return /^[\w:-]+$/.test(pattern) ? `${prefix}:${pattern}` : `${prefix}:"${pattern}"`;
}

/**
 * The search for everything in an account, its lots included, but not in others whose name goes on
 * after it or has it as a part. The name alone does if there are none among `ids`.
 */
export function accountSearch(id: string, ids: string[]): string {
	const isPart = (other: string) => other !== id && other.toLowerCase().includes(id.toLowerCase());
	return ids.some(isPart) ? `acct:"^${literally(id)}(:[{]|$)"` : term('acct', literally(id));
}

/** The search for one transaction, by what someone knows about it. */
export function transactionSearch({ date, payee }: { date: string; payee: string }): string {
	return `date:${date} ${term('desc', literally(payee))}`;
}

/** The search for one transaction by its id, which finds it whatever becomes of it. */
export function idSearch(id: string): string {
	return term('tag', `id=^${literally(id)}$`);
}

/** The address one level up, or null for a main section. */
export function upFrom(pathname: string): string | null {
	const parents = pathname.split('/').filter(Boolean).slice(0, -1);
	return parents.length > 0 ? `/${parents.join('/')}` : null;
}

/** What a link to an address says. */
export function placeName(pathname: string): string {
	const route = Object.keys(PLACE_NAMES).find((id) =>
		new RegExp(`^${id.replace(/\[\w+\]/g, '[^/]+')}$`).test(pathname)
	);
	return (route && PLACE_NAMES[route]) || 'Back';
}
