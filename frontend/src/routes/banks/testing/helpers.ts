/** The banks most tests start from, and how to find and do things on their page. */

import { screen, waitFor, within } from '@testing-library/svelte';
import { tick } from 'svelte';
import { expect } from 'vitest';
import {
	backend,
	banks,
	choose,
	field,
	hrefOf,
	open,
	press,
	settle,
	submitOf,
	textOf,
	type
} from '../../accounts/testing/harness';
import type { StoredBankAccount, StoredConnection } from './fake-banks';

export const LEAVE = 'Leave it out';
export const ADD = 'Add it';
export const HERE = "It's already here";
export const CHOICES = [LEAVE, ADD, HERE];
export const KIND = 'What is it?';
export const OWED = 'Is this what you owe?';
export const WHICH = 'Which account?';
export const SINCE = 'Bring in transactions since';

/** The names of the two connections of `addBanks`. */
export const TWO_BANKS = 'Chase, Ally Bank';
export const VANGUARD = 'Vanguard';

/**
 * Two connections with accounts that are in and accounts that are left out, so that one can be
 * mistaken for another. The books also have an account that no bank keeps and an archived one.
 */
export function addBanks() {
	const dollar = backend.addDollar();
	const add = (name: string, bank: string, balance: string, kind: 'checking' | 'savings') =>
		backend.addAccount({ name, bank, kind }, [[dollar, ['2026-12-01', balance]]]);
	const books = {
		everyday: add('Everyday', 'Chase', '1234.56', 'checking'),
		rainyDay: add('Rainy day', 'Ally Bank', '8000.10', 'savings'),
		cash: add('Cash', 'Vanguard', '300.25', 'checking'),
		wallet: backend.addAccount({ name: 'Wallet', kind: 'other' }),
		visa: backend.addAccount({ name: 'Visa', bank: 'Chase', kind: 'credit_card' }),
		old: backend.addAccount({ name: 'Old savings', closed: '2026-03-01' })
	};
	const listed = {
		checking: banks.accountAt('Chase', 'TOTAL CHECKING', '1234.56', { account: books.everyday }),
		savings: banks.accountAt('Ally Bank', 'Online Savings', '8000.10', {
			account: books.rainyDay
		}),
		sapphire: banks.accountAt('Chase', 'Sapphire', '450.25'),
		joint: banks.accountAt('Ally Bank', 'Joint', '77.05'),
		sweep: banks.accountAt('Vanguard', 'Cash Plus', '300.25', { account: books.cash }),
		roth: banks.accountAt('Vanguard', 'Roth IRA', '15400.99', { holdings: 3 }),
		trust: banks.accountAt('Vanguard', 'Trust', '-20.75')
	};
	const { checking, savings, sapphire, joint, sweep, roth, trust } = listed;
	const synced = '2026-12-24T20:04:00Z'; // 3:04 pm in New York
	// Most tests use the one that is second on the page, and would notice if the first one is used.
	const vanguard = banks.addConnection([sweep, roth, trust]);
	const twoBanks = banks.addConnection([checking, savings, sapphire, joint], { synced });
	return { books, listed, twoBanks, vanguard };
}

/** The button to the accounts that were left out. */
export const MORE = /^Bring in \d+ more accounts?$/;

/** Opens the page as it comes. What's left out of a bank that has more is behind a button. */
export async function openFolded(): Promise<void> {
	await open('/banks');
	await screen.findByRole('heading', { level: 1, name: 'Banks' });
	await settle();
}

/** Shows what's left out of every bank. */
export async function unfold(): Promise<void> {
	for (const button of screen.queryAllByRole('button', { name: MORE })) button.click();
	await settle();
}

export async function openBanks(): Promise<void> {
	await openFolded();
	await unfold();
}

// Finding things

/** The section of a connection, by its name. */
export const section = (name: string) => screen.getByRole('region', { name });

/** The form to connect, which is behind a button of the same name once there is a connection. */
export async function connectForm(): Promise<HTMLElement> {
	const name = 'Connect SimpleFIN';
	const button = screen.queryByRole('button', { name });
	if (!screen.queryByRole('form', { name }) && button) await press(name);
	return screen.findByRole('form', { name });
}

export const bringInForm = (connection: string) =>
	within(section(connection)).getByRole('form', { name: 'Accounts to bring in' });

/** The picker of an account that is left out. Its name may have the bank with it. */
export function picker(name: string | RegExp, scope: HTMLElement = document.body): HTMLElement {
	return within(scope).getByRole('combobox', { name });
}

/** What is chosen in a picker. */
export function chosen(select: HTMLElement): string {
	return (select as HTMLSelectElement).selectedOptions[0]?.textContent?.trim() ?? '';
}

/** Every picker of an account that is left out. */
const pickers = (scope: HTMLElement = document.body) =>
	within(scope)
		.queryAllByRole('combobox')
		.filter((select) => within(select).queryByRole('option', { name: LEAVE }));

/** What is chosen for each account that is left out, from top to bottom. */
export const choices = (scope?: HTMLElement) => pickers(scope).map(chosen);

const accountLinks = (scope: HTMLElement) =>
	within(scope)
		.queryAllByRole('link')
		.filter((link) => /^\/accounts\/./.test(hrefOf(link) ?? ''));

/** The link to an account that is in. */
export function linkTo(address: string, scope: HTMLElement = document.body): HTMLElement {
	const links = accountLinks(scope).filter((link) => hrefOf(link) === address);
	expect(links, `links to ${address}`).toHaveLength(1);
	return links[0]!;
}

/** The part of the page about one account: everything around its link or picker, up to the next. */
export function placeOf(mark: HTMLElement): HTMLElement {
	const isOnlyOne = (element: HTMLElement) =>
		[...accountLinks(element), ...pickers(element)].every((other) => other === mark);
	let place = mark;
	while (
		place.parentElement &&
		!place.parentElement.matches('form, section, [role="region"]') &&
		isOnlyOne(place.parentElement)
	) {
		place = place.parentElement;
	}
	return place;
}

/** The amounts of money in a text, with a minus sign or without, such as "-1,850.75". */
export function amountsIn(text: string): string[] {
	return [...text.matchAll(/([-\u2212]?)\$?(\d[\d,]*\.\d\d)(?!\d)/g)].map(
		([, sign, amount]) => `${sign ? '-' : ''}${amount}`
	);
}

const isBank = /^Bank( \(optional\))?$/;

/** The bank in the fields of a new account, whether it is chosen or typed. */
export function bankIn(place: HTMLElement): string {
	const bank = field(isBank, place);
	if (!(bank instanceof HTMLSelectElement)) return bank.value;
	const name = chosen(bank);
	return name === 'Another bank…' ? field('Bank name', place).value : name;
}

/** Everything typed or chosen on the page, from top to bottom. */
export function entered(): string[] {
	const fields = [...document.querySelectorAll<HTMLInputElement>('input, select, textarea')];
	return fields.map((one) => (one.type === 'checkbox' ? String(one.checked) : one.value));
}

/** The alerts in a part of the page, and whether they are all there are. */
export const alertsIn = (scope: HTMLElement) =>
	within(scope)
		.queryAllByRole('alert')
		.filter((alert) => textOf(alert) !== '');

/** The page tries a few times before it says that the app can't be reached. */
export const PATIENCE = { timeout: 15_000 };

/** That a reason is shown in a form, as an alert or at its field: at once, or with `PATIENCE`. */
export async function expectReason(
	form: () => HTMLElement,
	reason: string,
	patience?: typeof PATIENCE
): Promise<void> {
	await waitFor(() => {
		const alerts = alertsIn(form()).map(textOf);
		const atFields = within(form())
			.queryAllByRole('textbox')
			.filter((one) => one.getAttribute('aria-invalid') === 'true')
			.map((one) => one.getAttribute('aria-describedby') ?? '')
			.flatMap((ids) => ids.split(' ').map((id) => document.getElementById(id)))
			.map((element) => element?.textContent ?? '');
		expect([...alerts, ...atFields].join('\n')).toContain(reason);
	}, patience);
}

// Doing things

/** Chooses what to do with an account that is left out, and returns the part about it. */
export async function decide(name: string | RegExp, choice: string): Promise<HTMLElement> {
	await choose(picker(name), choice);
	await settle();
	return placeOf(picker(name));
}

/**
 * Presses the button of a form, or Enter in it. As in a browser, neither does anything while the
 * button is disabled.
 */
export async function submit(form: HTMLElement): Promise<void> {
	submitOf(form).click();
	await tick();
}

/** Fills in what a new account is. */
export async function addAs(name: string | RegExp, kind: string): Promise<HTMLElement> {
	const place = await decide(name, ADD);
	await choose(field(KIND, place), kind);
	return placeOf(picker(name));
}

/** What the last request asked to bring in, without what it left empty. */
export function askedFor(): { path: string; since: unknown; accounts: unknown[] } {
	const { path, body } = backend.sent.at(-1)!;
	const filled = (value: unknown): unknown =>
		typeof value === 'object' && value !== null
			? Object.fromEntries(
					Object.entries(value)
						.filter(([, part]) => part !== null && part !== '')
						.map(([key, part]) => [key, filled(part)])
				)
			: value;
	return { path, since: body.since, accounts: (body.accounts as unknown[]).map(filled) };
}

export const pathOf = ({ id }: StoredConnection, what: string) => `/api/connections/${id}/${what}`;

/** An account at the bank, as it is asked for by its id. */
export const as = ({ id }: StoredBankAccount, how: object) => ({ id, ...how });

export async function typeToken(form: HTMLElement, token: string): Promise<void> {
	await type(field('Setup token', form), token);
}

/** That a token is nowhere in the page, its fields, its address or what the browser keeps. */
export function expectNowhere(token: string): void {
	const places = {
		page: document.documentElement.outerHTML,
		fields: entered().join('\n'),
		address: window.location.href,
		reads: backend.reads.join('\n'),
		kept: JSON.stringify([{ ...localStorage }, { ...sessionStorage }])
	};
	for (const [place, text] of Object.entries(places)) expect(text, place).not.toContain(token);
}

// Plaid

export const CHASE = 'Chase';
export const CONTINUE = 'Continue at Plaid';
export const WAITING = 'Waiting for you to finish at Plaid…';
export const NO_HISTORY_YET =
	'Waiting for your bank to send its history. This can take a few minutes.';

/** What Chase shares through Plaid, which says what each account is. */
export function atPlaid() {
	const kinds = { checking: 'checking', card: 'credit_card', ira: 'investments' } as const;
	return {
		checking: banks.accountAt(CHASE, 'Plaid Checking', '110.25', {
			...{ kind: kinds.checking, last4: '0000' }
		}),
		card: banks.accountAt(CHASE, 'Plaid Card', '-410.75', { kind: kinds.card, last4: '3333' }),
		ira: banks.accountAt(CHASE, 'Plaid IRA', '320.76', {
			...{ kind: kinds.ira, last4: '5555', holdings: 2 }
		})
	};
}

/** Chase at Plaid with these accounts, as someone connected it before. */
export function addPlaid(
	accounts: StoredBankAccount[] = Object.values(atPlaid()),
	more: Partial<StoredConnection> = {}
): StoredConnection {
	return banks.addConnection(accounts, { provider: 'plaid', ...more });
}

/** Presses a button that leads to Plaid, and returns the link to it. */
export async function goToPlaid(name: string, scope?: HTMLElement): Promise<HTMLAnchorElement> {
	await press(name, scope);
	return screen.findByRole<HTMLAnchorElement>('link', { name: CONTINUE });
}

/** Whether someone is looking at the page. */
export function show(isVisible: boolean): void {
	const [visibilityState, hidden] = [isVisible ? 'visible' : 'hidden', !isVisible];
	Object.defineProperty(document, 'visibilityState', {
		configurable: true,
		value: visibilityState
	});
	Object.defineProperty(document, 'hidden', { configurable: true, value: hidden });
	document.dispatchEvent(new Event('visibilitychange', { bubbles: true }));
	window.dispatchEvent(new Event(isVisible ? 'focus' : 'blur'));
}

/** Comes back from Plaid's page, which is in another tab. */
export async function comeBack(): Promise<void> {
	show(false);
	await settle();
	show(true);
	await settle();
}

/** How often the page has asked whether someone has finished at Plaid. */
export const timesAsked = () =>
	backend.reads.filter((path) => path === '/api/connections/plaid/links/finish').length;
