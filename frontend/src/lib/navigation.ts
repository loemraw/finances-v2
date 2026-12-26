/** The main sections, and the way one level up from any page. */

/** The main sections, in the order the main navigation shows them. */
export const MAIN_SECTIONS = [
	{ label: 'Accounts', href: '/accounts' },
	{ label: 'Transactions', href: '/transactions' },
	{ label: 'Budgets', href: '/budgets' },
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

/** The search for everything in an account, its lots included, but not in others under it. */
export function accountSearch(id: string): string {
	const name = id.replace(/[\\^$.|?*+()[\]{}]/g, '\\$&').replaceAll('"', '.');
	return `acct:"^${name}(:[{]|$)"`;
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
