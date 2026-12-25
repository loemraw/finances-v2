/** Stand-ins for the two SvelteKit modules the pages use: `$app/state` and `$app/navigation`. */

import { SvelteURL } from 'svelte/reactivity';

const ORIGIN = 'http://localhost:3000';

function routeOf(url: URL): { id: string; params: Record<string, string> } {
	const [, section, id, action] = url.pathname.split('/');
	if (section !== 'accounts') return { id: url.pathname, params: {} };
	if (id === undefined || id === 'new') return { id: url.pathname, params: {} };
	const route = action === undefined ? '/accounts/[id]' : `/accounts/[id]/${action}`;
	return { id: route, params: { id: decodeURIComponent(id) } };
}

class FakePage {
	url = $state.raw<URL>(new SvelteURL('/accounts', ORIGIN));
	params = $state.raw<Record<string, string>>({});
	route = $state.raw<{ id: string | null }>({ id: '/accounts' });
	status = $state.raw(200);
	error = $state.raw<{ message: string } | null>(null);
}

export const page = new FakePage();

/** Every place a page asked to go, in order. */
export const destinations: string[] = [];

export function visit(path: string): void {
	page.url = new SvelteURL(path, ORIGIN);
	const { id, params } = routeOf(page.url);
	page.params = params;
	page.route = { id };
	page.status = 200;
	page.error = null;
}

/** As when the address belongs to no page, and the error page is shown for it. */
export function visitNowhere(path: string): void {
	visit(path);
	page.params = {};
	page.route = { id: null };
	page.status = 404;
	page.error = { message: 'Not Found' };
}

/** Like the real one, a page never sees the address of another page: it is replaced first. */
export async function goto(target: string | URL): Promise<void> {
	const url = new SvelteURL(target, page.url);
	destinations.push(url.pathname + url.search);
	if (routeOf(url).id === routeOf(page.url).id) visit(url.href);
}
