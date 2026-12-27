/** Stand-ins for the two SvelteKit modules the app uses: `$app/state` and `$app/navigation`. */

import { onMount, tick, type Component } from 'svelte';
import { SvelteURL } from 'svelte/reactivity';
import type { Snapshot } from '@sveltejs/kit';

const ORIGIN = 'http://localhost:3000';

type PageFile = () => Promise<{ default: Component }>;

/**
 * Every page of the app, by its route, such as `/accounts/[id]`. One that only leads to another
 * page has a `load` and nothing to show, which is null here.
 */
export const PAGES: Record<string, PageFile | null> = {
	...Object.fromEntries(
		Object.keys(import.meta.glob('/src/routes/**/+page.ts')).map((file) => [routeIn(file), null])
	),
	...Object.fromEntries(
		Object.entries(import.meta.glob<{ default: Component }>('/src/routes/**/+page.svelte')).map(
			([file, load]) => [routeIn(file), load]
		)
	)
};

/** The route of a file in `src/routes`. */
export function routeIn(file: string): string {
	return file.replace('/src/routes', '').replace(/\/\+[^/]+$/, '') || '/';
}

/** The route of an address, and what stands in it, decoded as SvelteKit does. */
export function routeOf(url: URL): { id: string; params: Record<string, string> } {
	const parts = url.pathname.split('/').filter(Boolean);
	const names = Object.keys(PAGES).sort(
		(a, b) => Number(a.includes('[')) - Number(b.includes('['))
	);
	for (const id of names) {
		const pattern = id.split('/').filter(Boolean);
		const isMatch = (part: string, index: number) => part.startsWith('[') || part === parts[index];
		if (pattern.length !== parts.length || !pattern.every(isMatch)) continue;
		const params = pattern.flatMap((part, index) =>
			part.startsWith('[') ? [[part.slice(1, -1), decodeURIComponent(parts[index]!)]] : []
		);
		return { id, params: Object.fromEntries(params) };
	}
	return { id: url.pathname, params: {} };
}

/** An address in one way of writing it, because a `:` may be encoded or not. */
export function normal(address: string | URL): string {
	const { pathname, searchParams } = new SvelteURL(address, ORIGIN);
	const path = pathname
		.split('/')
		.map((part) => encodeURIComponent(decodeURIComponent(part)))
		.join('/');
	const query = searchParams.toString();
	return query ? `${path}?${query}` : path;
}

class FakePage {
	url = $state.raw<URL>(new SvelteURL('/accounts', ORIGIN));
	params = $state.raw<Record<string, string>>({});
	route = $state.raw<{ id: string | null }>({ id: '/accounts' });
	status = $state.raw(200);
	error = $state.raw<{ message: string } | null>(null);
	data = $state.raw<Record<string, unknown>>({});
	/** What `goto` was given to keep with the address. */
	state = $state.raw<object>({});
}

export const page = new FakePage();

/** What a page may export for SvelteKit to use. */
interface Exports {
	snapshot?: Snapshot<unknown>;
}

class Shown {
	Page = $state.raw<Component<{ data: Record<string, unknown> }, Exports>>(() => ({}));
	instance = $state.raw<Exports | null>(null);
}

/** The component of the page that is open. */
export const shown = new Shown();

export type MoveType = 'enter' | 'link' | 'goto' | 'popstate';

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
	start(path: string, type: MoveType = 'link'): () => void {
		let end = () => {};
		const complete = new Promise<void>((resolve) => (end = resolve));
		const to = { url: new URL(path, ORIGIN) };
		this.move = {
			from: { url: page.url },
			to,
			type,
			willUnload: false,
			delta: type === 'popstate' ? -1 : null,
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
 * How to load and show another address of the page that is open, and how to load all of its data
 * again.
 * The harness knows how.
 */
export const move = {
	within: (path: string, keepFocus = false): Promise<void> =>
		Promise.reject(new Error(`Nothing can show ${path} yet, keeping the focus: ${keepFocus}`)),
	reload: async (path: string): Promise<Record<string, unknown>> => ({ path })
};

/** The addresses of a tab, for Back, each with what the page kept for when it's shown again. */
interface Entry {
	path: string;
	state: object;
	snapshot?: unknown;
}
let entries: Entry[] = [];
let position = -1;

/** Starts a new tab. */
export function forgetHistory(): void {
	entries = [];
	position = -1;
	sessionStorage.clear();
}

/** What Back leads to. */
export function previous(): Entry {
	const entry = entries[position - 1];
	if (!entry) throw new Error('There is nothing to go back to');
	return entry;
}

/** Keeps what the page that is open wants to have again, and goes on to another entry. */
export function enter(path: string, type: MoveType): void {
	const snapshot = shown.instance?.snapshot;
	const left = entries[position];
	if (left && snapshot) left.snapshot = snapshot.capture();
	if (type === 'popstate') position--;
	else entries = [...entries.slice(0, ++position), { path, state: {} }];
}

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

/** Every place a page asked to go, in order, as `normal` writes it. */
export const destinations: string[] = [];

export function visit(path: string, data: Record<string, unknown> = {}): void {
	page.url = new SvelteURL(path, ORIGIN);
	const { id, params } = routeOf(page.url);
	page.params = params;
	page.route = { id };
	page.status = 200;
	page.error = null;
	page.data = data;
	const entry = entries[position];
	if (asked?.path === normal(page.url) && entry) entry.state = asked.state;
	page.state = entry?.state ?? {};
	asked = null;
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
export async function goto(target: string | URL, options: GotoOptions = {}): Promise<void> {
	const url = new SvelteURL(target, page.url);
	destinations.push(normal(url));
	begin();
	asked = { path: normal(url), state: options.state ?? {} };
	if (routeOf(url).id === routeOf(page.url).id) {
		await move.within(url.pathname + url.search, options.keepFocus);
	}
}

interface GotoOptions {
	keepFocus?: boolean;
	state?: object;
}

/** Where `goto` was last asked to go, with what it was given to keep. */
let asked: { path: string; state: object } | null = null;

/** Changes what is kept with the address, without going anywhere. */
export function replaceState(_: string | URL, state: object): void {
	page.state = state;
	const entry = entries[position];
	if (entry) entry.state = state;
}

type Callback = (move: object) => void;
type When = 'before' | 'on' | 'after';
const callbacks: Record<When, Callback[]> = { before: [], on: [], after: [] };

const calls = (when: When) => (callback: Callback) =>
	onMount(() => {
		callbacks[when].push(callback);
		return () => {
			callbacks[when] = callbacks[when].filter((other) => other !== callback);
		};
	});

export const beforeNavigate = calls('before');
export const onNavigate = calls('on');
/** Calls back whenever the app has arrived somewhere, also where the component came from. */
export const afterNavigate = calls('after');

/** Tells the page that is open about a move, as SvelteKit describes it. */
export function tell(when: When, from: URL | null, type: MoveType, to: URL, more = {}): void {
	const place = (url: URL) => {
		const { id, params } = routeOf(url);
		return { url, params, route: { id } };
	};
	const move = {
		...{ from: from && place(from), to: place(to), type, willUnload: false },
		...{ delta: type === 'popstate' ? -1 : undefined, complete: Promise.resolve() },
		...more
	};
	for (const callback of callbacks[when]) callback(move);
}

/** Whether the page that is open lets someone go to an address. */
export function mayLeave(path: string, type: MoveType): boolean {
	let isCancelled = false;
	const cancel = () => (isCancelled = true);
	tell('before', page.url, type, new SvelteURL(path, ORIGIN), { cancel });
	return !isCancelled;
}

/**
 * What SvelteKit does once a page is shown. The focus goes back to the top, unless the page has
 * moved it by then or has a field with `autofocus`.
 */
export function arrived(focused: Element | null, keepFocus: boolean): void {
	if (!keepFocus && document.activeElement === focused && focused instanceof HTMLElement) {
		const field = document.querySelector<HTMLElement>('[autofocus]');
		if (field) field.focus();
		else focused.blur();
	}
}

/** Gives a page that is shown again what it kept. */
export function restore(): void {
	const entry = entries[position];
	if (entry && 'snapshot' in entry) shown.instance?.snapshot?.restore(entry.snapshot);
}

/** Runs `load` again for the address the app is at, and gives the page what it returns. */
export async function invalidateAll(): Promise<void> {
	const isLatest = begin();
	const data = await move.reload(page.url.pathname + page.url.search);
	if (!isLatest()) return;
	page.data = data;
	await tick();
}
