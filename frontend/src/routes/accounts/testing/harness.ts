import { readFileSync } from 'node:fs';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { tick, type ComponentProps } from 'svelte';
import { afterEach, beforeEach, expect, vi } from 'vitest';
import { clearUnsaved } from '../../transactions/unsaved.svelte';
import { FakeTransactions } from '../../transactions/testing/fake-transactions';
import { FakeBackend, STALE, type StoredAccount } from './fake-backend';
import * as kit from './fake-kit.svelte';
import { FakeBudget } from '../../budgets/testing/fake-budget';
import Host from './Host.svelte';
import { FakeBanks } from '../../banks/testing/fake-banks';
import { FakeChanges } from '../../changes/testing/fake-changes';
import { FakeFlow } from '../../flow/testing/fake-flow';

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
	const { afterNavigate, beforeNavigate, goto, invalidateAll, onNavigate, replaceState } =
		await import('./fake-kit.svelte');
	return { afterNavigate, beforeNavigate, goto, invalidateAll, onNavigate, replaceState };
});

/** Nothing is laid out here, so whatever draws to the room it has is told that there is enough. */
const ROOM = { width: 1000, height: 600 };
/** How much there is now. A test may take some of it away before it opens a page. */
export const room = { ...ROOM };
class FakeResizeObserver implements ResizeObserver {
	constructor(private readonly tell: ResizeObserverCallback) {}
	observe(target: Element): void {
		const size = [{ inlineSize: room.width, blockSize: room.height }];
		const contentRect = new DOMRect(0, 0, room.width, room.height);
		const sizes = { borderBoxSize: size, contentBoxSize: size, devicePixelContentBoxSize: size };
		queueMicrotask(() => this.tell([{ target, contentRect, ...sizes }], this));
	}
	unobserve(): void {}
	disconnect(): void {}
}
globalThis.ResizeObserver = FakeResizeObserver;
for (const name of ['clientWidth', 'offsetWidth']) {
	Object.defineProperty(HTMLElement.prototype, name, { get: () => room.width, configurable: true });
}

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

/** The transactions in the backend's books. */
export let transactions = new FakeTransactions(backend);

/** Where the pages asked to go. */
export const destinations = kit.destinations;

/** What the budget counts, and its targets. */
export let budget = new FakeBudget(backend);

/** The address of the page that is open. */
export const address = () => kit.normal(kit.page.url);

/** The banks that are connected, and SimpleFIN behind them. */
export let banks = new FakeBanks(backend);

/** What changed in the books, for the page that explains it. */
export let changes = new FakeChanges(backend);

/** Where money came from and went. */
export let flow = new FakeFlow(backend);

/** The address of an account's page, or of one below it such as `/edit`. */
export function pathTo(account: StoredAccount | string, below = ''): string {
	const id = typeof account === 'string' ? account : account.id;
	return `/accounts/${encodeURIComponent(id)}${below}`;
}

/** Where a link leads, written as `pathTo` does. */
export function hrefOf(link: HTMLElement): string | null {
	const href = link.getAttribute('href');
	return href && kit.normal(href);
}

/** That a link leads to an address, however it is encoded. */
export function expectLeadsTo(link: HTMLElement, path: string): void {
	expect(hrefOf(link)).toBe(kit.normal(path));
}

// The API client keeps the `fetch` and `Request` it finds when it is first imported, which is
// why the pages are only imported by `open`.
globalThis.Request = BrowserRequest;
globalThis.fetch = (input, init) => {
	if (loading) backend.mistakes.push('`load` asked for something without the `fetch` it was given');
	return backend.fetch(input, init);
};

/** Whether a `load` is running while no page is open that could ask for anything itself. */
let loading = false;

type Data = Record<string, unknown>;
type Load = (event: object) => Promise<Data> | Data;
type LoadFile = () => Promise<{ load?: Load }>;

const byRoute = (files: Record<string, unknown>) =>
	Object.fromEntries(
		Object.entries(files).map(([file, load]) => [kit.routeIn(file), load as LoadFile])
	);
const pageLoads = byRoute(import.meta.glob('/src/routes/**/+page.ts'));
const layoutLoads = byRoute(import.meta.glob('/src/routes/**/+layout.ts'));

/** What the layouts loaded. As in SvelteKit, that is kept from page to page, see `layoutData`. */
let layouts = new Map<string, { data: Data; usesAddress: boolean }>();

/** The page that is open, and how to close it. */
let shown: { withLayout: boolean; close: () => void } | null = null;

beforeEach(() => {
	vi.useFakeTimers({ toFake: ['Date'], now: new Date(NOW) });
	expect(new Date().getDate(), 'the tests run in New York time').toBe(24);
	backend = new FakeBackend();
	transactions = new FakeTransactions(backend);
	destinations.length = 0;
	kit.navigating.reset();
	kit.forgetHistory();
	room.width = ROOM.width;
	budget = new FakeBudget(backend);
	shown = null;
	loading = false;
	layouts = new Map();
	banks = new FakeBanks(backend);
	changes = new FakeChanges(backend);
	flow = new FakeFlow(backend);
	clearUnsaved(); // stays from page to page in an open tab, and each test starts a new one
});

afterEach(async () => {
	await settle(); // or a late request would reach the next test's backend
	listener?.disconnect();
	vi.useRealTimers();
	cleanup(); // before anything can fail, or the page would stay for the next test
	expect(backend.mistakes, 'requests the backend has no answer for').toEqual([]);
});

/** The same thing, telling `onRead` when something is read from it. */
function watched<T extends object>(thing: T, onRead: () => void): T {
	return new Proxy(thing, {
		get(target, name) {
			onRead();
			const value: unknown = Reflect.get(target, name, target);
			return typeof value === 'function' ? value.bind(target) : value;
		}
	});
}

/**
 * Runs a `load` with the only things it may use. As in SvelteKit, it depends on the address once
 * it reads something from it, which `onAddress` tells.
 */
async function run(file: LoadFile | undefined, url: URL, onAddress = () => {}): Promise<Data> {
	const load = (await file?.())?.load;
	if (!load) return {};
	const event = {
		params: watched(kit.routeOf(url).params, onAddress),
		url: watched(url, onAddress),
		fetch: (input: RequestInfo | URL, init?: RequestInit) => backend.fetch(input, init)
	};
	const strict = new Proxy(event, {
		get(target, name) {
			if (name in target) return target[name as keyof typeof event];
			backend.mistakes.push(`\`load\` used \`${String(name)}\` from its event`);
		}
	});
	return (await load(strict)) ?? {};
}

/** What a layout loads. Moving to another page loads it again only if it depends on the address. */
async function layoutData(route: string, url: URL): Promise<Data> {
	const kept = layouts.get(route);
	if (kept && !kept.usesAddress) return kept.data;
	let usesAddress = false;
	const data = await run(layoutLoads[route], url, () => (usesAddress = true));
	layouts.set(route, { data, usesAddress });
	return data;
}

/** Everything a page gets as its data: what the layouts around it loaded, and what it did. */
async function dataFor(path: string): Promise<Data> {
	const url = new URL(path, window.location.href);
	const { id } = kit.routeOf(url);
	const around = Object.keys(layoutLoads)
		.filter((route) => route === '/' || id === route || id.startsWith(`${route}/`))
		.sort((a, b) => a.length - b.length);
	loading = shown === null;
	try {
		const parts = await Promise.all([
			...around.map((route) => layoutData(route, url)),
			run(pageLoads[id], url)
		]);
		return Object.assign({}, ...parts);
	} finally {
		loading = false;
	}
}

/**
 * Loads what is at an address, as SvelteKit does when a link to it is followed. The page that is
 * open stays as it is until the returned function is called. That shows the new one, or gives
 * the new data to the one that is open when it is the same page at another address. It does
 * nothing if a page has reloaded or gone somewhere else by then, because that cancels the move.
 *
 * The app's layout, with its navigation, is only around the page for tests that ask for it.
 */
export async function prepare(
	path: string,
	withLayout = false,
	keepFocus = false,
	how: kit.MoveType = 'link'
): Promise<() => Promise<void>> {
	const type = shown ? how : 'enter';
	const from = shown && kit.page.url;
	if (shown && !kit.mayLeave(path, type)) return async () => {};
	const isLatest = kit.begin();
	const arrive = shown ? kit.navigating.start(path, type) : () => {};
	const { id } = kit.routeOf(new URL(path, window.location.href));
	if (!(id in kit.PAGES)) throw new Error(`There is no page at ${path} yet`);
	const data = await dataFor(path); // which throws where a page redirects to
	const load = kit.PAGES[id];
	if (!load) throw new Error(`The page at ${path} has nothing to show and leads nowhere`);
	const { default: Page } = await load();
	const Layout = withLayout ? (await import('../../+layout.svelte')).default : null;
	return async () => {
		if (!isLatest()) return;
		const focused = document.activeElement;
		kit.enter(path, type);
		kit.tell('on', from, type, new URL(path, window.location.href));
		kit.visit(path, data);
		kit.shown.Page = Page as unknown as typeof kit.shown.Page;
		if (shown?.withLayout !== withLayout) {
			close();
			const props = { Layout } as unknown as ComponentProps<typeof Host>;
			shown = { withLayout, close: render(Host, { props }).unmount };
		}
		await tick();
		arrive();
		kit.arrived(focused, keepFocus);
		kit.tell('after', from, type, kit.page.url);
		if (type === 'popstate') kit.restore();
		await tick();
	};
}

/** Leaves the page that is open, for none. */
export function close(): void {
	shown?.close();
	shown = null;
}

/** Goes to an address, and waits until it is shown. */
export async function open(path: string, withLayout = false): Promise<void> {
	const show = await prepare(path, withLayout);
	await show();
}

/** Follows a link on the page that is open, which has the focus then. */
export async function follow(link: HTMLElement): Promise<void> {
	const href = link.getAttribute('href');
	expect(href, 'where the link leads').not.toBeNull();
	const { pathname, search, hash } = new URL(href!, kit.page.url);
	link.focus();
	let isHandled = false;
	const watch = (event: Event) => {
		isHandled = event.defaultPrevented; // by the page, which then goes there itself
		event.preventDefault(); // nothing leads anywhere here
	};
	window.addEventListener('click', watch, { once: true });
	await fireEvent.click(link);
	window.removeEventListener('click', watch);
	const isHere = pathname + search === kit.page.url.pathname + kit.page.url.search;
	if (!isHandled && hash && isHere) {
		document.getElementById(decodeURIComponent(hash.slice(1)))?.focus();
	} else if (!isHandled) {
		const keepFocus = link.closest('[data-sveltekit-keepfocus]') !== null;
		const show = await prepare(pathname + search, shown?.withLayout, keepFocus);
		await show();
	}
	await settle();
}

/** Goes back to where the page before was left, as the browser's own button does. */
export async function goBack(): Promise<void> {
	const show = await prepare(kit.previous().path, shown?.withLayout, false, 'popstate');
	await show();
	await settle();
}

kit.move.within = async (path, keepFocus) => {
	const show = await prepare(path, shown?.withLayout, keepFocus, 'goto');
	await show();
};
kit.move.reload = (path) => {
	layouts.clear();
	return dataFor(path);
};

/** Lets anything already under way finish, before checking that nothing more happened. */
export async function settle(): Promise<void> {
	let quiet = 0;
	for (let turn = 0; turn < 100 && quiet < 5; turn++) {
		await new Promise((resolve) => setTimeout(resolve, 0));
		quiet = backend.pending === 0 ? quiet + 1 : 0;
	}
}

const LIVE = ['status', 'alert', 'log'].map((role) => `[role="${role}"]`);
const REGIONS = [...LIVE, '[aria-live="polite"]', '[aria-live="assertive"]', 'output'].join();
let listener: MutationObserver | null = null;

/**
 * What screen readers say by themselves from now on. A live region is read when its words change.
 * One that comes to the page with its words in it often isn't, so that doesn't count.
 */
export function listen(): string[] {
	const heard: string[] = [];
	const regions = () =>
		[...document.querySelectorAll(REGIONS)].filter((one) => !one.parentElement?.closest(REGIONS));
	const known = new Map(regions().map((region) => [region, textOf(region)]));
	listener?.disconnect();
	listener = new MutationObserver(() => {
		for (const region of regions()) {
			const words = textOf(region);
			if (words && known.has(region) && known.get(region) !== words) heard.push(words);
			known.set(region, words);
		}
	});
	listener.observe(document.body, { subtree: true, childList: true, characterData: true });
	return heard;
}

// Finding things

type Scope = HTMLElement;
type Label = string | RegExp;

export function field(label: Label, scope: Scope = document.body): HTMLInputElement {
	return within(scope).getByLabelText<HTMLInputElement>(label, {
		selector: 'input, select, textarea'
	});
}

export async function findField(label: Label, scope: Scope = document.body) {
	return waitFor(() => field(label, scope));
}

export function noField(label: Label, scope: Scope = document.body): boolean {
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

/** What the app's stylesheets say about white space. From the disk: Vitest empties imported ones. */
const WHITE_SPACE = ['patterns', 'custom'].flatMap((file) =>
	[
		...readFileSync(`src/lib/design/${file}.css`, 'utf8')
			.replace(/\/\*[^]*?\*\//g, '')
			.matchAll(/([^{};]+)\{[^{}]*\bwhite-space:\s*([\w-]+)[^{}]*\}/g)
	].map(([, selector, value]) => ({ selector: selector!.trim(), value: value! }))
);

/** Whether text in an element is shown with the line breaks and spaces it has. */
function keepsWhiteSpace(element: Element): boolean {
	for (let at: Element | null = element; at; at = at.parentElement) {
		const styled = WHITE_SPACE.filter(({ selector }) => at!.matches(selector)).at(-1)?.value;
		const value = styled ?? (at.tagName === 'PRE' ? 'pre' : null);
		if (value) return ['pre', 'pre-wrap', 'break-spaces'].includes(value);
	}
	return false;
}

/** That an alert says this with the same line breaks and spaces, and shows them. */
export async function findAlertAsWritten(words: string): Promise<void> {
	await waitFor(() => {
		const saying = screen
			.getAllByRole('alert')
			.flatMap((alert) => [alert, ...alert.querySelectorAll('*')])
			.filter((element) => element.textContent.includes(words));
		expect(saying, 'alerts with every line break and space').not.toEqual([]);
		// The last one is the innermost.
		expect(keepsWhiteSpace(saying.at(-1)!), 'the white space is shown').toBe(true);
	});
}

/** What the page says about a save that stayed on the page. */
export function statusText(): string {
	return screen
		.queryAllByRole('status')
		.map((status) => status.textContent.replace(/\s+/g, ' ')) // as a browser shows it
		.join('\n');
}

export async function expectFieldError(
	label: Label,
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

/**
 * The form to choose the main asset, which may be on the page already or behind a button of the
 * same name.
 */
export async function openMainForm(): Promise<HTMLElement> {
	const name = 'Choose your main asset';
	const form = () => screen.queryByRole('form', { name });
	await waitFor(() => expect(form() ?? screen.getByRole('button', { name })).toBeVisible());
	if (!form()) await press(name);
	return screen.findByRole('form', { name });
}

/** Chooses something new in the form for the main asset, which asks for its code and its name. */
export async function fillInMain(form: HTMLElement, code: string, name: string): Promise<void> {
	const picker = within(form).queryByRole('combobox');
	if (picker) await choose(picker, 'Something new…');
	await type(await findField('Code', form), code);
	await type(await findField('Name (optional)', form), name);
}

/** The button that sends a form. */
export function submitOf(form: HTMLElement): HTMLButtonElement {
	const buttons = within(form).getAllByRole<HTMLButtonElement>('button');
	const submits = buttons.filter((button) => button.type === 'submit');
	expect(submits).toHaveLength(1);
	return submits[0]!;
}

const CONTROLS = ['button', 'link', 'radio', 'tab'] as const;

/** Presses a button or a choice, or goes where a link leads, whichever has this name. */
export async function pick(name: Label): Promise<void> {
	const find = () => CONTROLS.flatMap((role) => screen.queryAllByRole(role, { name }));
	await waitFor(() => expect(find()).toHaveLength(1));
	const [control] = find();
	const href = control!.getAttribute('href');
	control!.focus();
	if (href !== null) {
		const path = new URL(href, kit.page.url).href.replace(kit.page.url.origin, '');
		await open(path, shown?.withLayout);
	} else await fireEvent.click(control!);
	await settle();
}

/** Whether a long list has a next page. */
export const offersOlder = () => screen.queryByRole('button', { name: 'Show older' }) !== null;

/** Asks for older ones as with a keyboard, which leaves the focus on the button. */
export async function showOlderFromKeyboard(): Promise<void> {
	const button = await screen.findByRole('button', { name: 'Show older' });
	button.focus();
	await press('Show older');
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

/** What is said when something was changed elsewhere since it was opened. */
export const CHANGED = STALE;

// Doing things

export async function type(input: HTMLInputElement, value: string): Promise<void> {
	input.focus();
	await fireEvent.input(input, { target: { value } });
	await fireEvent.change(input);
}

/** Chooses with the mouse, or on a phone. */
export async function choose(select: HTMLElement, option: string): Promise<void> {
	const found = await within(select).findByRole<HTMLOptionElement>('option', { name: option });
	await fireEvent.pointerDown(select);
	await fireEvent.mouseDown(select);
	select.focus();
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
