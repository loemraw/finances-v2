/** The books most tests start from, and how to find and do things on the transactions pages. */

import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { tick } from 'svelte';
import { expect, vi } from 'vitest';
import { labelsIn, retype, textIn, typeHere, typeOver } from '$lib/ui/testing/editor';
import {
	address,
	backend,
	choose,
	destinations,
	field,
	findField,
	noField,
	open,
	pick,
	press,
	settle,
	textOf,
	transactions,
	type
} from '../../accounts/testing/harness';

// The names of the transactions in `addBooks`, as buttons and pickers call them.
export const RENT = 'Rent, Dec 20';
export const HARDWARE = 'Corner Hardware, Dec 10';
export const WHOLE_FOODS = 'Whole Foods, Dec 1';
export const MARKET = 'Whole Market, Nov 15';

/** An everyday account and savings at one bank. */
export function addAccounts(): void {
	backend.addDollar();
	backend.addAccount({ name: 'Checking', bank: 'Ally Bank' });
	backend.addAccount({ name: 'Savings', bank: 'Ally Bank', kind: 'savings' });
}

/** The groups of categories in a picker. */
export type Direction = 'Money out' | 'Money in';

/** The categories in a picker, in their groups. */
export function groupsOf(select: HTMLSelectElement): Record<string, string[]> {
	return Object.fromEntries(
		[...select.querySelectorAll('optgroup')].map((group) => [
			group.label,
			[...group.querySelectorAll('option')].map((option) => option.text.trim())
		])
	);
}

/** Picks a category from one of the groups, for one that is in both. */
export async function chooseIn(select: HTMLElement, group: Direction, name: string): Promise<void> {
	await choose(within(select).getByRole('group', { name: group }), name);
}

/** Four transactions, all but the newest to review. Two are found by "whole". */
export function addBooks() {
	addAccounts();
	return {
		market: transactions.add(
			'2026-11-15 ! Whole Market\n    Expenses:Food:Groceries  31.75 USD\n    Assets:Ally Bank:Checking'
		),
		wholeFoods: transactions.add(
			[
				'2026-12-01 ! Whole Foods | weekly shop',
				'    Expenses:Food:Groceries  84.20 USD  ; with the coupon',
				'    Assets:Ally Bank:Checking',
				'    ; receipt in the drawer'
			].join('\n')
		),
		hardware: transactions.add(
			'2026-12-10 ! Corner Hardware\n    Expenses:Household  19.90 USD\n    Assets:Ally Bank:Checking'
		),
		rent: transactions.add(
			'2026-12-20 * Rent\n    Expenses:Rent  1,500.00 USD\n    Assets:Ally Bank:Checking'
		)
	};
}

export async function openList(path = '/transactions'): Promise<HTMLElement> {
	await open(path);
	return screen.findByRole('table', { name: 'Transactions' });
}

export const detailsOf = (who: string) => screen.getByRole('button', { name: `Details of ${who}` });

/** The row of a transaction, which has the button for its details. */
export function row(who: string): HTMLElement {
	const found = detailsOf(who).closest<HTMLElement>('tr, [role="row"]');
	expect(found, `the row of ${who}`).not.toBeNull();
	return found!;
}

export const words = (who: string) => textOf(row(who));

/** What is said about a transaction in its row, or right below it. */
export function wordsAt(who: string): string {
	const said = [words(who)];
	let next = row(who).nextElementSibling;
	while (next && !next.querySelector('[aria-label^="Details of "]')) {
		said.push(textOf(next));
		next = next.nextElementSibling;
	}
	return said.join(' ');
}

/** The transactions that are listed, from top to bottom. */
export const listed = () =>
	screen
		.queryAllByRole('button', { name: /^Details of / })
		.map((button) => (button.getAttribute('aria-label') ?? textOf(button)).slice(11));

export const picker = (who: string) =>
	screen.getByRole<HTMLSelectElement>('combobox', { name: `Category for ${who}` });

/** That the page and the books agree on a category, and on whether it needs a look. */
export async function expectCategory(
	{ who, id }: { who: string; id: string },
	{ account, name, toReview }: { account: string; name: string; toReview: boolean }
): Promise<void> {
	expect(transactions.get(id)).toMatchObject({
		categories: [account],
		review: toReview ? 'to_review' : 'reviewed'
	});
	await waitFor(() => {
		expect(picker(who)).toHaveDisplayValue(name);
		if (toReview) expect(words(who)).toContain('To review');
		else expect(words(who)).not.toContain('To review');
	});
}

/**
 * An amount in dollars, as money or as the quantity it is, with a minus sign only if `amount`
 * has one, and never with a plus sign.
 */
export function expectMoney(text: string, amount: string): void {
	const digits = amount.replace('−', '').replaceAll('.', '\\.');
	const found = [...text.matchAll(new RegExp(`([−+-]?)\\s?\\$?(?<![\\d.,])${digits}(?!\\d)`, 'g'))];
	expect(found, `"${amount}" in "${text}"`).not.toHaveLength(0);
	for (const [, sign] of found) expect(sign, text).toBe(amount.startsWith('−') ? '−' : '');
}

/** What is searched for according to the address. */
export const searched = () => new URL(address(), window.location.href).searchParams.get('q') ?? '';

export const searchBox = () => field('Search transactions');

/** Types a search and sends it, whether the page waits for that or searches as one types. */
export async function startSearch(q: string): Promise<void> {
	const box = await findField('Search transactions');
	await type(box, q);
	const isUnhandled = await fireEvent.keyDown(box, { key: 'Enter' });
	if (box.form && isUnhandled && (await fireEvent.submit(box.form))) {
		// Nobody took it, so SvelteKit goes where a plain form leads.
		const data = [...new FormData(box.form)].map(([name, value]) => [name, String(value)]);
		void open(`/transactions?${new URLSearchParams(data)}`);
	}
}

/** The same, and waits until the address says so. */
export async function search(q: string): Promise<void> {
	await startSearch(q);
	await waitFor(() => expect(searched()).toBe(q));
}

/** The form for a new category, once "Something new…" is chosen, filled in. */
export async function fillInCategory(name: string, direction: Direction) {
	await type(await findField('Name'), name);
	const radio = screen.queryByRole('radio', { name: direction });
	if (radio) await fireEvent.click(radio);
	else await choose(screen.getByRole('option', { name: direction }).closest('select')!, direction);
	const form = field('Name').closest('form');
	expect(form, 'the form with the name').not.toBeNull();
	return form!;
}

/** The field with the text of a transaction. */
export const editor = () => screen.getByRole('textbox', { name: 'hledger text' });

/**
 * A text without the transaction's id. It isn't something to edit, so tests don't care whether it's
 * in the editor and hidden, or not there at all. In a comment, a comma divides it from the rest.
 */
export const withoutId = (text: string) => text.replace(/(?: {2};|,) id:t\d+(?=\n|$)/, '');

/** What is typed there. */
export const written = () => withoutId(textIn(editor()));

/** The same of what is in the books. */
export const inBooks = (id: string) => withoutId(transactions.textOf(id));

/** The texts that hledger was asked about, the last one at the end. */
export const askedAbout = () => transactions.asked.map(withoutId);

/** Types something else over all of it. */
export async function write(text: string): Promise<void> {
	typeOver(editor(), text);
	await tick();
}

/** Types something else over some words, as someone who changes only those. */
export async function rewrite(words: string, others: string): Promise<void> {
	retype(editor(), words, others);
	await tick();
}

/** Lets time pass, also on the clock, which stands still in the tests. */
async function pause(ms: number): Promise<void> {
	await new Promise((resolve) => setTimeout(resolve, ms));
	vi.setSystemTime(Date.now() + ms);
}

/** What a suggestion is called, without the full name of its account, which is behind that. */
const shortNameOf = (said: string) =>
	said.startsWith('New category')
		? said
		: said.replace(/ (Assets|Liabilities|Equity|Income|Expenses):\S.*$/, '');

/** The names in the list of suggestions, from top to bottom. Empty when it isn't open. */
export function suggested(): string[] {
	const list = screen.queryByRole('listbox', { name: 'Suggestions' });
	return list ? within(list).getAllByRole('option').map(textOf).map(shortNameOf) : [];
}

/** Those that Enter would take, which is one at most. */
export function marked(): string[] {
	const list = screen.queryByRole('listbox', { name: 'Suggestions' });
	if (!list) return [];
	return within(list).queryAllByRole('option', { selected: true }).map(textOf).map(shortNameOf);
}

export const suggestion = (name: string | RegExp) =>
	within(screen.getByRole('listbox', { name: 'Suggestions' })).getByRole('option', {
		name: (said) => (typeof name === 'string' ? shortNameOf(said) === name : name.test(said))
	});

/** Types where the cursor is, letter by letter. `rewrite` leaves it behind what it wrote. */
export async function typeAt(text: string): Promise<void> {
	typeHere(editor(), text);
	await tick();
}

/** Waits until the suggestions are there, and as long as it takes someone to see them. */
export async function findSuggestion(name: string | RegExp): Promise<HTMLElement> {
	await waitFor(() => expect(suggestion(name)).toBeInTheDocument());
	await pause(120);
	return suggestion(name);
}

/** Everything a mouse or a finger tells a page about a press. */
export async function pressWith(pointer: 'mouse' | 'touch', on: HTMLElement): Promise<void> {
	const [as, inside] = [{ pointerType: pointer, button: 0 }, () => document.contains(on)];
	await fireEvent.pointerDown(on, as);
	if (pointer === 'mouse') await fireEvent.mouseDown(on, { button: 0 });
	else await fireEvent.touchStart(on);
	if (inside()) await fireEvent.pointerUp(on, as);
	if (pointer === 'touch' && inside()) {
		// Browsers send these after a tap, for pages that only know a mouse.
		await fireEvent.touchEnd(on);
		if (inside()) await fireEvent.mouseDown(on, { button: 0 });
	}
	if (inside()) await fireEvent.mouseUp(on, { button: 0 });
	if (inside()) await fireEvent.click(on);
	await tick();
}

/** What is said at the ends of its lines. */
export const labels = () => labelsIn(editor());

/** Opens a transaction, and returns its text once it is there. */
export async function openText(who: string, id: string): Promise<string> {
	await fireEvent.click(detailsOf(who));
	await waitFor(() => expect(written()).toBe(inBooks(id)));
	return written();
}

/** Goes from the list to the form for a new transaction, and fills in what is given. */
export async function openAdding(
	values: Record<string, string>,
	list = '/transactions'
): Promise<void> {
	await openList(list);
	await pick('Add transaction');
	await findField('Payee');
	await waitFor(() => within(field('Account')).getAllByRole('option', { name: /Checking/ }));
	await fill(values);
}

export async function fill(values: Record<string, string>): Promise<void> {
	for (const [label, value] of Object.entries(values)) {
		const control = field(label);
		if (control.tagName === 'SELECT') await choose(control, value);
		else await type(control, value);
	}
}

/** Follows where a save led, if it led somewhere, and waits for the list. */
export async function backInList(): Promise<void> {
	await waitFor(() => {
		const isDone = destinations.length > 0 || noField('Payee');
		expect(isDone, 'the form is closed').toBe(true);
	});
	await settle();
	const target = destinations.at(-1);
	if (target) await openList(target);
}

export const markIn = (who: string) =>
	within(row(who)).getByRole<HTMLButtonElement>('button', { name: 'Mark as reviewed' });

/** Presses a key, and returns whether the browser goes on with what it does by itself. */
export async function pressKey(control: HTMLElement, key: string): Promise<boolean> {
	const goesOn = await fireEvent.keyDown(control, { key });
	await fireEvent.keyUp(control, { key });
	return goesOn;
}

/** Goes through choices with the arrow keys, each of which is chosen on the way. */
export async function goThrough(select: HTMLSelectElement, choices: string[]): Promise<void> {
	select.focus();
	for (const name of choices) {
		if (await fireEvent.keyDown(select, { key: 'ArrowDown' })) {
			within(select).getByRole<HTMLOptionElement>('option', { name }).selected = true;
			await fireEvent.input(select);
			await fireEvent.change(select);
		}
		await fireEvent.keyUp(select, { key: 'ArrowDown' });
		expect(select, 'what was chosen last').toHaveDisplayValue(name);
		expect(select, 'the picker keeps the focus').toHaveFocus();
	}
}

/** Goes on to another control with the Tab key. */
export async function tabTo(control: HTMLElement): Promise<void> {
	if (document.activeElement instanceof HTMLElement) {
		await fireEvent.keyDown(document.activeElement, { key: 'Tab' });
	}
	control.focus();
	await fireEvent.keyUp(control, { key: 'Tab' });
}

/** Presses a button as a person does, which moves the focus to it. */
export async function click(button: HTMLElement): Promise<void> {
	button.focus();
	await fireEvent.click(button);
}

/** Takes the focus away from a control that is disabled, as browsers do, without any event. */
export function dropDisabledFocus(): void {
	if (!document.activeElement?.matches(':disabled')) return;
	const events = ['focus', 'focusin', 'blur', 'focusout'];
	const silence = (event: Event) => event.stopImmediatePropagation();
	for (const name of events) window.addEventListener(name, silence, true);
	const other = document.body.appendChild(document.createElement('button'));
	other.focus(); // jsdom only lets go of the focus for something else
	other.remove();
	for (const name of events) window.removeEventListener(name, silence, true);
}

/** Asks to delete the open transaction, up to the question. */
export async function askToDelete(): Promise<void> {
	await press('Delete transaction');
	await screen.findByRole('button', { name: 'Keep it' });
	await settle();
}
