/** Stand-ins for the two SvelteKit modules the pages use: `$app/state` and `$app/navigation`. */

import { SvelteURL } from 'svelte/reactivity';

const ORIGIN = 'http://localhost:3000';

function routeOf(url: URL): { id: string; params: Record<string, string> } {
	const [, section, id, action] = url.pathname.split('/');
	if (section !== 'accounts') return { id: url.pathname, params: {} };
	if (id === undefined || id === 'new') return { id: url.pathname, params: {} };
	return { id: `/accounts/[id]/${action ?? ''}`, params: { id: decodeURIComponent(id) } };
}

class FakePage {
	url = $state.raw<URL>(new SvelteURL('/accounts', ORIGIN));
	params = $state.raw<Record<string, string>>({});
}

export const page = new FakePage();

/** Every place a page asked to go, in order. */
export const destinations: string[] = [];

export function visit(path: string): void {
	page.url = new SvelteURL(path, ORIGIN);
	page.params = routeOf(page.url).params;
}

/** Like the real one, a page never sees the address of another page: it is replaced first. */
export async function goto(target: string | URL): Promise<void> {
	const url = new SvelteURL(target, page.url);
	destinations.push(url.pathname + url.search);
	if (routeOf(url).id === routeOf(page.url).id) visit(url.href);
}
