/** The one place that knows how the pages fit together, so that no page writes down an address. */

/** The main sections, in the order the main navigation shows them. */
export const MAIN_SECTIONS = [
	{ label: 'Accounts', href: '/accounts' },
	{ label: 'Transactions', href: '/transactions' },
	{ label: 'Budgets', href: '/budgets' }
];

/** What a link that goes up to each route says, unless its page knows a better name. */
const PLACE_NAMES: Record<string, string> = {
	'/accounts': 'All accounts',
	'/accounts/[id]': 'Account'
};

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
