import { fireEvent, screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import { backend, press, settle, transactions } from '../accounts/testing/harness';
import {
	addBooks,
	editor,
	findSuggestion,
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
		await pressKey(editor(), 'Enter');
		await waitFor(() => expect(written()).toMatch(/^2026-12-01 ! Whole Foods /));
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

describe('a category that is not in the books', () => {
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
