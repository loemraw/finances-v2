import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { tick, type Component } from 'svelte';
import { afterEach, beforeEach, expect, vi } from 'vitest';
import { FakeBackend } from './fake-backend';
import * as kit from './fake-kit.svelte';
import Host from './Host.svelte';

/**
 * Renders the real pages with only HTTP and SvelteKit's own modules faked.
 *
 * It is always 9:30 pm on December 24, 2026 in New York, where the UTC date is already the 25th.
 */

process.env.TZ = 'America/New_York';
export const NOW = '2026-12-25T02:30:00Z';

vi.mock('$app/state', async () => {
	const { navigating, page } = await import('./fake-kit.svelte');
	return { navigating, page };
});
vi.mock('$app/navigation', async () => {
	const { goto, invalidateAll } = await import('./fake-kit.svelte');
	return { goto, invalidateAll };
});

/** A browser resolves relative addresses and has its own kind of abort signal; Node does neither. */
const NodeRequest = globalThis.Request;
class BrowserRequest extends NodeRequest {
	constructor(input: RequestInfo | URL, init?: RequestInit) {
		const { signal, ...rest } = init ?? {};
		super(typeof input === 'string' ? new URL(input, window.location.href).href : input, rest);
		const browserSignal = signal ?? (input instanceof BrowserRequest ? input.signal : null);
		if (browserSignal) Object.defineProperty(this, 'signal', { value: browserSignal });
	}
}

export let backend = new FakeBackend();

/** Where the pages asked to go. */
export const destinations = kit.destinations;

/** The address of the page that is open. */
export const address = () => kit.page.url.pathname + kit.page.url.search;

// The API client keeps the `fetch` and `Request` it finds when it is first imported, which is
// why the pages are only imported by `open`.
globalThis.Request = BrowserRequest;
globalThis.fetch = (input, init) => {
	if (loading) backend.mistakes.push('`load` asked for something without the `fetch` it was given');
	return backend.fetch(input, init);
};

/** Whether a `load` is running while no page is open that could ask for anything itself. */
let loading = false;

const pages = {
	list: () => import('../+page.svelte'),
	new: () => import('../new/+page.svelte'),
	account: () => import('../[id]/+page.svelte'),
	edit: () => import('../[id]/edit/+page.svelte')
};

type Data = Record<string, unknown>;
type Load = (event: object) => Promise<Data> | Data;
const loads = import.meta.glob<{ load: Load }>('../**/+page.ts');
const folders = { list: '..', new: '../new', account: '../[id]', edit: '../[id]/edit' };

function pageAt(path: string): keyof typeof pages {
	const [, , id, action] = path.split('?')[0]!.split('/');
	if (id === undefined) return 'list';
	if (id === 'new') return 'new';
	return action === 'edit' ? 'edit' : 'account';
}

/** The page that is open, and how to close it. */
let shown: { name: keyof typeof pages; close: () => void } | null = null;

beforeEach(() => {
	vi.useFakeTimers({ toFake: ['Date'], now: new Date(NOW) });
	expect(new Date().getDate(), 'the tests run in New York time').toBe(24);
	backend = new FakeBackend();
	destinations.length = 0;
	kit.navigating.reset();
	shown = null;
	loading = false;
});

afterEach(async () => {
	await settle(); // or a late request would reach the next test's backend
	vi.useRealTimers();
	expect(backend.mistakes, 'requests the backend has no answer for').toEqual([]);
});

/** Runs the `load` for an address with the only things it may use. */
async function dataFor(path: string): Promise<Data> {
	const module = await loads[`${folders[pageAt(path)]}/+page.ts`]?.();
	if (!module) return {};
	const url = new URL(path, window.location.href);
	const event = {
		params: kit.routeOf(url).params,
		url,
		fetch: (input: RequestInfo | URL, init?: RequestInit) => backend.fetch(input, init)
	};
	const strict = new Proxy(event, {
		get(target, name) {
			if (name in target) return target[name as keyof typeof event];
			backend.mistakes.push(`\`load\` used \`${String(name)}\` from its event`);
		}
	});
	loading = shown === null;
	try {
		return await module.load(strict);
	} finally {
		loading = false;
	}
}

/**
 * Loads what is at an address, as SvelteKit does when a link to it is followed. The page that is
 * open stays as it is until the returned function is called. That shows the new one, or gives
 * the new data to the one that is open when it is the same page at another address. It does
 * nothing if a page has reloaded or gone somewhere else by then, because that cancels the move.
 */
export async function prepare(path: string): Promise<() => Promise<void>> {
	const isLatest = kit.begin();
	const arrive = shown ? kit.navigating.start(path) : () => {};
	const name = pageAt(path);
	const { default: Page } = await pages[name]();
	const data = await dataFor(path);
	return async () => {
		if (!isLatest()) return;
		if (shown?.name !== name) {
			close();
			kit.visit(path, data);
			const { unmount } = render(Host, {
				props: { Page: Page as unknown as Component<{ data: Data }> }
			});
			shown = { name, close: unmount };
		} else {
			kit.visit(path, data);
		}
		await tick();
		arrive();
		await tick();
	};
}

/** Leaves the page that is open, for none. */
export function close(): void {
	shown?.close();
	shown = null;
}

/** Goes to an address, and waits until it is shown. */
export async function open(path: string): Promise<void> {
	const show = await prepare(path);
	await show();
}

kit.move.within = open;
kit.move.load = dataFor;

/** Lets anything already under way finish, before checking that nothing more happened. */
export async function settle(): Promise<void> {
	let quiet = 0;
	for (let turn = 0; turn < 100 && quiet < 5; turn++) {
		await new Promise((resolve) => setTimeout(resolve, 0));
		quiet = backend.pending === 0 ? quiet + 1 : 0;
	}
}

// Finding things

type Scope = HTMLElement;

export function field(label: string, scope: Scope = document.body): HTMLInputElement {
	return within(scope).getByLabelText<HTMLInputElement>(label, {
		selector: 'input, select, textarea'
	});
}

export async function findField(label: string, scope: Scope = document.body) {
	return waitFor(() => field(label, scope));
}

export function noField(label: string, scope: Scope = document.body): boolean {
	return within(scope).queryByLabelText(label, { selector: 'input, select, textarea' }) === null;
}

/** The words in an element, with a space between separate pieces, without a select's options. */
export function textOf(element: Element): string {
	const pieces: string[] = [];
	const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
	while (walker.nextNode()) {
		const parent = walker.currentNode.parentElement;
		if (!parent?.closest('option, script, style')) {
			pieces.push(walker.currentNode.textContent ?? '');
		}
	}
	return pieces.join(' ').replace(/\s+/g, ' ').trim();
}

/** The words on the page that aren't in a table. */
export function textOutsideTables(): string {
	const copy = document.body.cloneNode(true) as HTMLElement;
	for (const table of copy.querySelectorAll('table, [role="table"]')) table.remove();
	return textOf(copy);
}

/** How often an amount appears, not counting longer amounts it is a part of. */
export function countAmount(text: string, amount: string): number {
	const literal = amount.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
	return [...text.matchAll(new RegExp(`(?<![\\d.,$−-])${literal}(?![\\d]|[.,]\\d)`, 'g'))].length;
}

export function expectAmount(text: string, amount: string): void {
	expect(countAmount(text, amount), `"${amount}" in "${text}"`).toBeGreaterThan(0);
}

/** What a row says, including the full names of buttons that show a shorter label. */
function rowWords(row: HTMLElement): string {
	const names = [...row.querySelectorAll('[aria-label]')].map((e) => e.getAttribute('aria-label'));
	return [textOf(row), ...names].join(' ');
}

/** The one row about `name`: an account, a bank, a date, or an asset as its button calls it. */
export function rowOf(table: HTMLElement, name: string): HTMLElement {
	const rows = within(table)
		.getAllByRole('row')
		.filter((row) => rowWords(row).includes(name));
	expect(rows, `rows about ${name}`).toHaveLength(1);
	return rows[0]!;
}

/** Which of these names each row is about, from top to bottom. */
export function outline(table: HTMLElement, names: string[]): string[] {
	return within(table)
		.getAllByRole('row')
		.flatMap((row) => names.filter((name) => rowWords(row).includes(name)));
}

/** The words of the smallest element around `element` that mentions `name`. */
export function lineAround(element: HTMLElement, name: string): string {
	let line: HTMLElement | null = element;
	while (line && !textOf(line).includes(name)) line = line.parentElement;
	expect(line, `something about ${name}`).not.toBeNull();
	return textOf(line!);
}

export async function findAlert(words: string): Promise<void> {
	await waitFor(() => {
		const alerts = screen.getAllByRole('alert').map((alert) => alert.textContent);
		expect(alerts.join('\n')).toContain(words);
	});
}

/** What the page says about a save that stayed on the page. */
export function statusText(): string {
	return screen
		.queryAllByRole('status')
		.map((status) => status.textContent)
		.join('\n');
}

export async function expectFieldError(
	label: string,
	message: string,
	scope: () => Scope = () => document.body
): Promise<void> {
	await waitFor(() => {
		expect(field(label, scope())).toHaveAttribute('aria-invalid', 'true');
		expect(field(label, scope())).toHaveAccessibleDescription(expect.stringContaining(message));
	});
}

/**
 * Every button but the one that was pressed, by the names that must be among them. While a save
 * is running they are all disabled, and after it fails they all work again.
 */
export async function expectOthers(
	state: 'disabled' | 'enabled',
	pressed: HTMLElement,
	names: string[]
): Promise<void> {
	await waitFor(() => {
		for (const name of names) expect(screen.getByRole('button', { name })).toBeInTheDocument();
		for (const button of screen.getAllByRole('button')) {
			if (button === pressed) continue;
			if (state === 'disabled') expect(button).toBeDisabled();
			else expect(button).toBeEnabled();
		}
	});
}

/** Whether pressing the "Cancel" link would leave the page. */
export async function canLeaveByCancel(): Promise<boolean> {
	const cancel = screen.getByText('Cancel');
	const link = cancel.closest('a');
	if (!link?.hasAttribute('href') || link.getAttribute('aria-disabled') === 'true') return false;
	let prevented = false;
	const watch = (event: Event) => {
		prevented = event.defaultPrevented;
		event.preventDefault(); // there is nowhere to go to here
	};
	window.addEventListener('click', watch, { once: true });
	await fireEvent.click(cancel);
	window.removeEventListener('click', watch);
	return !prevented;
}

/** The links above the page's heading. */
export function linksAbove(): HTMLElement[] {
	const heading = screen.getByRole('heading', { level: 1 });
	return screen
		.queryAllByRole('link')
		.filter((link) => link.compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING);
}

/** The only link above the page's heading, which must have this name. */
export function linkAbove(name: string): HTMLElement {
	const [link, ...others] = linksAbove();
	expect(others).toEqual([]);
	expect(link).toHaveAccessibleName(name);
	return link!;
}

/** The names in a select, which must be the browser's own, from top to bottom. */
export function optionsOf(select: HTMLElement): string[] {
	expect(select).toBeInstanceOf(HTMLSelectElement);
	return within(select)
		.getAllByRole('option')
		.map((option) => option.textContent?.trim() ?? '');
}

const OWE_HINT = 'Use a minus sign for money you owe.';

/** That the typed sign is all that says whether something is owned or owed. */
export function expectSignDecides(quantity: HTMLElement, hint: 'with a hint' | 'without'): void {
	expect(screen.queryAllByRole('radio')).toEqual([]);
	expect(screen.queryByText(/own it or owe it/i)).toBeNull();
	if (hint === 'with a hint') {
		expect(quantity).toHaveAccessibleDescription(expect.stringContaining(OWE_HINT));
	} else {
		expect(textOf(document.body)).not.toContain(OWE_HINT);
	}
	// The iPhone's number pads have no minus sign.
	expect(quantity).toHaveProperty('type', 'text');
	expect(['', 'text']).toContain(quantity.getAttribute('inputmode') ?? '');
}

/** Quantities as they may be typed, and as they must be sent. */
export const SIGNED = [
	['450', '450'],
	['-450', '-450'],
	['\u2212450', '-450'], // a real minus sign, as the pages show it
	['-1,850.75', '-1850.75'],
	['-0', '0']
] as const;

/** Quantities that must be refused, all as not being a number. */
export const NOT_QUANTITIES = ['-1,5', '--5', '-'];

// Doing things

export async function type(input: HTMLInputElement, value: string): Promise<void> {
	input.focus();
	await fireEvent.input(input, { target: { value } });
	await fireEvent.change(input);
}

export async function choose(select: HTMLElement, option: string): Promise<void> {
	const found = await within(select).findByRole<HTMLOptionElement>('option', { name: option });
	found.selected = true;
	await fireEvent.input(select);
	await fireEvent.change(select);
}

export async function press(name: string, scope: Scope = document.body): Promise<void> {
	const button = await within(scope).findByRole('button', { name });
	// A page may still be catching up with a save that just failed.
	await waitFor(() => expect(button).toBeEnabled());
	await fireEvent.click(button);
}
