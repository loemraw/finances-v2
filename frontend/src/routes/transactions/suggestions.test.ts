import { fireEvent, screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import { backend, press, settle, textOf, transactions } from '../accounts/testing/harness';
import { select, selectedIn } from '$lib/ui/testing/editor';
import {
	addBooks,
	editor,
	findSuggestion,
	marked,
	openList,
	openText,
	pressKey,
	pressWith,
	rewrite,
	suggested,
	typeAt,
	WHOLE_FOODS,
	written
} from './testing/helpers';

const GROCERIES = 'Expenses:Food:Groceries';
const PART = `    ${GROCERIES}  84.20 USD  ; with the coupon`;
const PETS = 'Expenses:Food:Pets';
const NEW_PETS = `New category ${PETS}`;

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const lineOf = (start: string) =>
	written()
		.split('\n')
		.find((line) => line.startsWith(start));

/** Opens a purchase, with a card and two shops in the books besides. */
async function openPurchase(): Promise<string> {
	const { wholeFoods } = addBooks();
	backend.addAccount({ name: 'Sapphire', bank: 'Chase', kind: 'credit_card' });
	for (const day of ['02', '03']) {
		const shop = `2026-11-${day} * Whole Market`;
		transactions.add(`${shop}\n    Expenses:Household  5.00 USD\n    Assets:Ally Bank:Checking`);
	}
	await openList();
	await openText(WHOLE_FOODS, wholeFoods);
	return wholeFoods;
}

/** Empties the line of the category, and types there. */
async function typeAccount(text: string): Promise<void> {
	await rewrite(PART, '    ');
	await typeAt(text);
}

const names = () => suggested().join('\n');

describe('suggestions in a text', () => {
	it.each([
		{ typed: 'groc', shows: 'Food: Groceries', account: GROCERIES },
		{ typed: 'FOOD', shows: 'Food: Groceries', account: GROCERIES },
		{ typed: 'chase', shows: /Sapphire/, account: 'Liabilities:Chase:Sapphire' },
		{ typed: 'sapp', shows: /Sapphire/, account: 'Liabilities:Chase:Sapphire' },
		{ typed: 'Expenses:Hou', shows: 'Household', account: 'Expenses:Household' }
	])('find an account by "$typed"', async ({ typed, shows, account }) => {
		await openPurchase();
		await typeAccount(typed);
		const found = await findSuggestion(shows);

		expect(names(), 'nothing else').not.toMatch(/\bRent\b/);
		expect(editor(), 'one goes on typing').toHaveFocus();
		await pressWith('mouse', found);
		await waitFor(() => expect(lineOf('    E') ?? lineOf('    L')).toBe(`    ${account}  `));
		await typeAt('84.20 USD');
		expect(written()).toContain(`\n    ${account}  84.20 USD`);
	});

	it('keep the amount that is there, and what comes after it', async () => {
		await openPurchase();
		await rewrite(GROCERIES, '');
		await typeAt('rent');
		await pressWith('mouse', await findSuggestion('Rent'));

		await waitFor(() => expect(written()).toContain('Expenses:Rent'));
		expect(written()).toContain('\n    Expenses:Rent  84.20 USD  ; with the coupon\n');
	});

	it('have the payees that are used most first', async () => {
		await openPurchase();
		await rewrite('Whole Foods', '');
		await typeAt('whol');
		await findSuggestion('Whole Market');
		expect(suggested()).toEqual(['Whole Market', 'Whole Foods']);

		await pressWith('mouse', await findSuggestion('Whole Market'));
		await waitFor(() =>
			expect(written()).toMatch(/^2026-12-01 ! Whole Market {1,2}\| weekly shop/)
		);
	});

	it('have the assets in the books', async () => {
		await openPurchase();
		await rewrite('84.20 USD', '84.20 ');
		await typeAt('us');
		await pressWith('mouse', await findSuggestion(/USD/));
		await waitFor(() => expect(written()).toMatch(/Groceries {2}84\.20 USD\s+; with the coupon/));
	});

	it.each(['Enter', 'Tab'])('are taken with %s', async (key) => {
		await openPurchase();
		await typeAccount('groc');
		await findSuggestion('Food: Groceries');
		expect(await pressKey(editor(), key), 'the browser leaves it to the list').toBe(false);

		await waitFor(() => expect(suggested()).toEqual([]));
		expect(lineOf('    E')).toBe(`    ${GROCERIES}  `);
		expect(written().split('\n')).toHaveLength(4);
	});

	it('are gone through with the arrow keys', async () => {
		await openPurchase();
		await rewrite('Whole Foods', '');
		await typeAt('whol');
		await findSuggestion('Whole Market');
		await pressKey(editor(), 'ArrowDown');
		expect(marked()).toEqual(['Whole Market']);
		await pressKey(editor(), 'ArrowDown');
		expect(marked()).toEqual(['Whole Foods']);
		await pressKey(editor(), 'Enter');
		await waitFor(() => expect(written()).toMatch(/^2026-12-01 ! Whole Foods /));
	});

	it.each(['Enter', 'Tab'])('leave a new payee as it was typed with %s', async (key) => {
		const id = await openPurchase();
		await rewrite('Whole Foods', '');
		await typeAt('Whol');
		await findSuggestion('Whole Market');
		expect(marked(), 'a new name is as likely').toEqual([]);
		const typed = written();
		await pressKey(editor(), key);
		await waitFor(() => expect(suggested()).toEqual([]));
		expect(written(), 'the note stays where it is, too').toBe(typed);

		await press('Save');
		await waitFor(() => expect(transactions.get(id).payee).toBe('Whol'));
		expect(transactions.get(id).note).toBe('weekly shop');
	});

	it('leave a new payee as it was typed by someone who is faster than the list', async () => {
		await openPurchase();
		await rewrite('Whole Foods', '');
		await typeAt('Whol');
		await pressKey(editor(), 'Enter');
		await wait(300);
		expect(written()).toMatch(/^2026-12-01 ! Whol\s/);
		expect(written()).not.toContain('Whole Market');
	});

	it.each([
		{
			what: 'a payee',
			before: ['Whole Foods', 'Who Foods'],
			start: 'Who',
			typed: 'l',
			name: 'Whole Market',
			after: /^2026-12-01 ! Whole Market {1,2}\| weekly shop/
		},
		{
			what: 'an account',
			before: [GROCERIES, 'Expenses:Ren:Groceries'],
			start: 'Expenses:Ren',
			typed: 't',
			name: 'Rent',
			after: /\n {4}Expenses:Rent {2}84\.20 USD {2}; with the coupon\n/
		},
		{
			what: 'an asset',
			before: ['84.20 USD', '84.20 UDX'],
			start: '84.20 U',
			typed: 'S',
			name: /USD/,
			after: /Groceries {2}84\.20 USD\s+; with the coupon/
		}
	])('replace all of $what, also with the cursor in its middle', async (example) => {
		await openPurchase();
		await rewrite(example.before[0]!, example.before[1]!);
		select(editor(), example.start, example.start.length);
		await typeAt(example.typed);
		await pressWith('mouse', await findSuggestion(example.name));
		await waitFor(() => expect(written()).toMatch(example.after));
	});

	it('show all accounts and categories when a whole one is selected', async () => {
		await openPurchase();
		const before = written();
		select(editor(), GROCERIES);
		await findSuggestion('Food: Groceries');
		for (const name of ['Household', 'Rent', /Sapphire/, /Checking/, /Savings/]) {
			expect(await findSuggestion(name)).toBeInTheDocument();
		}
		expect(marked(), 'the present one').toEqual(['Food: Groceries']);
		expect(names()).not.toContain('New category');
		expect(selectedIn(editor())).toBe(GROCERIES);

		await pressKey(editor(), 'Enter');
		await waitFor(() => expect(suggested()).toEqual([]));
		expect(written()).toBe(before);
	});

	it('are taken with a tap', async () => {
		await openPurchase();
		await typeAccount('groc');
		await pressWith('touch', await findSuggestion('Food: Groceries'));

		await waitFor(() => expect(lineOf('    E')).toBe(`    ${GROCERIES}  `));
		await wait(300);
		expect(lineOf('    E'), 'only once').toBe(`    ${GROCERIES}  `);
	});

	it('open with Ctrl+Space, and Escape closes nothing else', async () => {
		await openPurchase();
		await rewrite(PART, '    ');
		expect(suggested()).toEqual([]);
		await fireEvent.keyDown(editor(), { key: ' ', code: 'Space', keyCode: 32, ctrlKey: true });
		await findSuggestion('Food: Groceries');
		await findSuggestion(/Sapphire/);
		const before = written();

		await pressKey(editor(), 'Escape');
		await waitFor(() => expect(suggested()).toEqual([]));
		expect(written()).toBe(before);
		expect(editor()).toHaveFocus();
		expect(await pressKey(editor(), 'Tab'), 'and Tab leaves again').toBe(true);
		expect(written()).toBe(before);
	});

	it('take back a taken one with one undo', async () => {
		await openPurchase();
		await typeAccount('groc');
		const before = written();
		await pressWith('mouse', await findSuggestion('Food: Groceries'));
		await waitFor(() => expect(written()).not.toBe(before));
		await fireEvent.keyDown(editor(), { key: 'z', ctrlKey: true });
		expect(written()).toBe(before);
	});
});

describe('a number without an asset', () => {
	/** Opens a purchase in yen, in books that have other assets. */
	async function openTrip(): Promise<string> {
		addBooks();
		for (const [symbol, name] of [
			['AUD', 'Australian Dollar'],
			['JPY', 'Japanese Yen']
		] as const) {
			backend.addAsset(symbol, name);
		}
		const id = transactions.add(
			'2026-12-06 ! Hotel\n    Expenses:Travel  9000 JPY  ; one night\n    Assets:Ally Bank:Checking  -9000 JPY'
		);
		await openList();
		await openText('Hotel, Dec 6', id);
		return id;
	}
	const offered = () => suggested().map((name) => name.replace('−', '-'));

	it.each(['7', '20', '-20', '20.5', '1,500.25'])(
		'is offered with the assets, first those of the transaction: %s',
		async (number) => {
			await openTrip();
			await rewrite('  9000 JPY', '  ');
			await typeAt(number);
			await waitFor(() => expect(offered().length).toBeGreaterThanOrEqual(3));

			expect(offered()[0]).toMatch(new RegExp(`^${number} JPY\\b`));
			for (const symbol of ['AUD', 'USD']) {
				expect(offered().some((name) => name.startsWith(`${number} ${symbol}`))).toBe(true);
			}
		}
	);

	it.each([
		{ what: 'Enter', take: () => pressKey(editor(), 'Enter') },
		{ what: 'Tab', take: () => pressKey(editor(), 'Tab') },
		{
			what: 'a tap',
			take: async () => pressWith('touch', await findSuggestion(/^20 JPY\b/))
		}
	])('gets its asset with $what', async ({ take }) => {
		const id = await openTrip();
		await rewrite('  9000 JPY', '  ');
		await rewrite('-9000 JPY', '-20 JPY');
		select(editor(), 'Travel  ', 'Travel  '.length);
		await typeAt('20');
		await findSuggestion(/^20 JPY\b/);
		await take();

		await waitFor(() => expect(written()).toMatch(/Expenses:Travel {2}20 JPY\s+; one night\n/));
		expect(suggested()).toEqual([]);
		await press('Save');
		await waitFor(() =>
			expect(transactions.get(id).change).toEqual([{ asset: 'JPY', quantity: '-20' }])
		);
	});

	it('is not offered with a second one when the asset is there already', async () => {
		await openTrip();
		await rewrite('  9000 JPY', '   JPY');
		select(editor(), 'Travel  ', 'Travel  '.length);
		await typeAt('20');
		await wait(400);
		expect(offered().filter((name) => name.startsWith('20'))).toEqual([]);
		expect(written()).toContain('Expenses:Travel  20 JPY  ; one night');
	});
});

describe('a category that is not in the books', () => {
	const ADD = 'Add it as a new category';

	it('is never marked by itself', async () => {
		await openPurchase();
		await rewrite(GROCERIES, '');
		await typeAt(PETS);
		await findSuggestion(NEW_PETS);
		expect(suggested()).toEqual([NEW_PETS]);
		expect(marked()).toEqual([]);
		const typed = written();
		await pressKey(editor(), 'Enter');
		await waitFor(() => expect(suggested()).toEqual([]));
		expect(written(), 'the amount stays at its account').toBe(typed);

		expect(await screen.findByRole('button', { name: ADD }, { timeout: 3000 })).toBeEnabled();
	});

	it('can be added when it was typed in full, and is only added by saving', async () => {
		const id = await openPurchase();
		await rewrite(GROCERIES, '');
		await typeAt(PETS);
		const typedAt = performance.now();
		await findSuggestion(NEW_PETS);
		await pressKey(editor(), 'Escape');
		const add = await screen.findByRole('button', { name: ADD }, { timeout: 3000 });
		expect(performance.now() - typedAt, 'not while someone is typing').toBeGreaterThan(900);
		expect(textOf(document.body)).toMatch(/\byet\b/);

		const typed = written();
		add.focus();
		await fireEvent.click(add);
		await waitFor(() => expect(screen.queryByRole('button', { name: ADD })).toBeNull());
		await settle();
		expect(written()).toBe(typed);
		expect(backend.sent).toEqual([]);
		expect(document.body, 'the focus is not lost').not.toHaveFocus();

		await press('Save');
		await waitFor(() => expect(transactions.get(id).categories).toEqual([PETS]));
		expect(backend.sent).toHaveLength(1);
		expect(backend.sent[0]!.body).toMatchObject({ new_categories: [PETS] });
	});

	it('is asked about neither when it was taken from the list, nor for an account', async () => {
		await openPurchase();
		await rewrite(GROCERIES, '');
		await typeAt(PETS);
		await pressWith('mouse', await findSuggestion(NEW_PETS));
		await waitFor(() => expect(suggested()).toEqual([]));
		await wait(1800);
		expect(screen.queryByRole('button', { name: ADD })).toBeNull();

		await rewrite(PETS, 'Assets:Ally Bank:Vacation');
		await wait(1800);
		expect(screen.queryByRole('button', { name: ADD }), 'made on Accounts').toBeNull();
	});

	it('is offered last, and only added by saving', async () => {
		const id = await openPurchase();
		await rewrite(GROCERIES, '');
		await typeAt(PETS);
		await findSuggestion(NEW_PETS);
		expect(suggested().at(-1)).toBe(NEW_PETS);
		await pressWith('mouse', await findSuggestion(NEW_PETS));
		await waitFor(() => expect(suggested()).toEqual([]));
		await settle();
		expect(backend.sent).toEqual([]);

		await press('Save');
		await waitFor(() => expect(transactions.get(id).categories).toEqual([PETS]));
		expect(backend.sent).toHaveLength(1);
		expect(backend.sent[0]!.body).toMatchObject({ new_categories: [PETS] });
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('comes after the ones that are there', async () => {
		await openPurchase();
		await typeAccount('Expenses:Food');
		await findSuggestion('New category Expenses:Food');
		expect(suggested()).toEqual(['Food: Groceries', 'New category Expenses:Food']);
	});

	it('is not added when it is not in the text any more', async () => {
		const id = await openPurchase();
		await rewrite(GROCERIES, '');
		await typeAt(PETS);
		await pressWith('mouse', await findSuggestion(NEW_PETS));
		await waitFor(() => expect(suggested()).toEqual([]));
		await rewrite(PETS, 'Expenses:Rent');
		await press('Save');

		await waitFor(() => expect(transactions.get(id).categories).toEqual(['Expenses:Rent']));
		expect(backend.sent).toHaveLength(1);
		expect(backend.sent[0]!.body.new_categories ?? []).toEqual([]);
	});

	it.each(['Assets:Ally Bank:Vacation', 'Liabilities:Chase:Freedom', GROCERIES])(
		'is not offered for "%s"',
		async (name) => {
			await openPurchase();
			await rewrite(PART, '    ');
			await typeAt(name);
			await wait(400);
			expect(names()).not.toContain('New category');
		}
	);
});
