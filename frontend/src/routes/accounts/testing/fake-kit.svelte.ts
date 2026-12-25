/** Stand-ins for the two SvelteKit modules the app uses: `$app/state` and `$app/navigation`. */

import { tick } from 'svelte';
import { SvelteURL } from 'svelte/reactivity';

const ORIGIN = 'http://localhost:3000';

export function routeOf(url: URL): { id: string; params: Record<string, string> } {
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
	data = $state.raw<Record<string, unknown>>({});
}

export const page = new FakePage();

interface Move {
	from: { url: URL } | null;
	to: { url: URL } | null;
	type: string | null;
	willUnload: boolean | null;
	delta: number | null;
	complete: Promise<void> | null;
}

/** Where the app is on its way to. Everything in it is null when it isn't moving. */
class FakeNavigating implements Move {
	private move = $state.raw<Move | null>(null);

	get from() {
		return this.move?.from ?? null;
	}
	get to() {
		return this.move?.to ?? null;
	}
	get type() {
		return this.move?.type ?? null;
	}
	get willUnload() {
		return this.move?.willUnload ?? null;
	}
	get delta() {
		return this.move?.delta ?? null;
	}
	get complete() {
		return this.move?.complete ?? null;
	}

	/** Sets out for `path`, and returns what ends the move. */
	start(path: string): () => void {
		let end = () => {};
		const complete = new Promise<void>((resolve) => (end = resolve));
		const to = { url: new URL(path, ORIGIN) };
		this.move = {
			from: { url: page.url },
			to,
			type: 'link',
			willUnload: false,
			delta: null,
			complete
		};
		const mine = this.move;
		return () => {
			if (this.move === mine) this.move = null;
			end();
		};
	}

	/** Forgets a move that never arrived. */
	reset(): void {
		this.move = null;
	}
}

export const navigating = new FakeNavigating();

/**
 * How to load and show another address of the page that is open, and how to load the one it is at.
 * The harness knows how.
 */
export const move = {
	within: async (path: string): Promise<void> => visit(path),
	load: async (path: string): Promise<Record<string, unknown>> => ({ path })
};

let latest: object;

/**
 * Starts a move or a reload, and returns whether it is still the latest. As in SvelteKit, one that
 * no longer is changes nothing: a page that reloads or goes somewhere cancels a move under way.
 */
export function begin(): () => boolean {
	const mine = {};
	latest = mine;
	return () => latest === mine;
}

/** Every place a page asked to go, in order. */
export const destinations: string[] = [];

export function visit(path: string, data: Record<string, unknown> = {}): void {
	page.url = new SvelteURL(path, ORIGIN);
	const { id, params } = routeOf(page.url);
	page.params = params;
	page.route = { id };
	page.status = 200;
	page.error = null;
	page.data = data;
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
	begin();
	if (routeOf(url).id === routeOf(page.url).id) await move.within(url.pathname + url.search);
}

/** Runs `load` again for the address the app is at, and gives the page what it returns. */
export async function invalidateAll(): Promise<void> {
	const isLatest = begin();
	const data = await move.load(page.url.pathname + page.url.search);
	if (!isLatest()) return;
	page.data = data;
	await tick();
}
