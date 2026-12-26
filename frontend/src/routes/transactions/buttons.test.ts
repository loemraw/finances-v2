import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import { beforeCursor } from '$lib/ui/testing/editor';
import { backend, press, settle, transactions } from '../accounts/testing/harness';
import {
	addBooks,
	click,
	editor,
	findSuggestion,
	labels,
	openList,
	openText,
	pressWith,
	rewrite,
	suggested,
	typeAt,
	WHOLE_FOODS,
	written
} from './testing/helpers';

const CHECKING = 'Assets:Ally Bank:Checking';
const SAVINGS = 'Assets:Ally Bank:Savings';
const LOAN = 'Liabilities:Ally Bank:Mortgage';

function button(name: string): HTMLElement | null {
	const group = screen.queryByRole('group', { name: 'Change the text' });
	return group && within(group).queryByRole('button', { name });
}

/** Presses one of the buttons that change the text, once it can be pressed. */
async function change(name: string): Promise<void> {
	await waitFor(() => expect(button(name)).toBeEnabled());
	await click(button(name)!);
	await settle();
}

const undo = () => fireEvent.keyDown(editor(), { key: 'z', ctrlKey: true });

/** What each part of a transaction in the books adds to its account. */
const partsOf = (id: string) =>
	transactions.get(id).postings.map(({ account, amount }) => [account, amount.quantity]);

/** Types the name of an account in the line that was put in, whatever is there already. */
async function typeName(name: string): Promise<void> {
	const already = beforeCursor(editor()).trimStart();
	expect(name.startsWith(already), `"${already}" is before the cursor`).toBe(true);
	await typeAt(name.slice(already.length));
}

async function openOne(text: string): Promise<string> {
	addBooks();
	backend.addAccount({ name: 'Mortgage', bank: 'Ally Bank', kind: 'loan' });
	const id = transactions.add(text);
	await openList();
	const { date, payee } = transactions.get(id);
	await openText(`${payee}, Dec ${Number(date.slice(8))}`, id);
	await waitFor(() => expect(labels()).not.toEqual({}));
	return id;
}

async function openPurchase(): Promise<string> {
	const { wholeFoods } = addBooks();
	await openList();
	await openText(WHOLE_FOODS, wholeFoods);
	await waitFor(() => expect(labels()).not.toEqual({}));
	return wholeFoods;
}

const NO_NOTE = `2026-12-05 ! Big Store\n    Expenses:Rent  5.00 USD\n    ${CHECKING}`;
const MOVE = `2026-12-05 * To savings\n    ${SAVINGS}  50.00 USD\n    ${CHECKING}`;

describe('the buttons that change a text', () => {
	it('are only those that make sense', async () => {
		await openPurchase();
		for (const name of ['Add a split', "It's a move", 'Mark as reviewed']) {
			await waitFor(() => expect(button(name), name).not.toBeNull());
		}
		expect(button('Mark to review')).toBeNull();
		expect(button('Add a note'), 'it has one already').toBeNull();
	});

	it('do not make a move of a move', async () => {
		await openOne(MOVE);
		await waitFor(() => expect(button('Mark to review')).not.toBeNull());
		expect(button("It's a move")).toBeNull();
		expect(button('Mark as reviewed')).toBeNull();
	});

	it.each(['Add a split', "It's a move", 'Mark as reviewed', 'Add a note'])(
		'change only the text, and one undo takes it back: %s',
		async (name) => {
			const id = await (name === 'Add a note' ? openOne(NO_NOTE) : openPurchase());
			const before = written();
			await change(name);
			expect(backend.sent).toEqual([]);
			expect(transactions.textOf(id)).toBe(before);
			await undo();
			expect(written()).toBe(before);
		}
	);

	it.each([
		{ what: 'the amount is at the category', amounts: ['  62.10 USD', ''] },
		{ what: 'the amount is at the account', amounts: ['', '  -62.10 USD'] },
		{ what: 'there are two amounts', amounts: ['  62.10 USD', '  -62.10 USD'] }
	])('split it, and the first category takes the rest: $what', async ({ amounts }) => {
		const lines = [
			`    Expenses:Food:Groceries${amounts[0]}  ; food`,
			`    ${CHECKING}${amounts[1]}`
		];
		const id = await openOne(['2026-12-05 ! Big Store', ...lines].join('\n'));
		await change('Add a split');
		expect(editor(), 'one can type right away').toHaveFocus();
		await typeName('Expenses:Household');
		await typeAt('  20.00 USD');
		await waitFor(() => expect(Object.values(labels()).join()).toMatch(/takes the rest, .?42\.10/));
		await press('Save');

		await waitFor(() => expect(backend.saved).toHaveLength(1));
		expect(partsOf(id).sort()).toEqual([
			[CHECKING, '-62.1'],
			['Expenses:Food:Groceries', '42.1'],
			['Expenses:Household', '20']
		]);
		expect(transactions.textOf(id)).toContain('; food');
	});

	it('split a mortgage payment, and the mortgage takes the rest', async () => {
		const id = await openOne(
			`2026-12-05 ! Mortgage payment\n    ${LOAN}  1500.00 USD\n    ${CHECKING}`
		);
		await change('Add a split');
		await typeName('Expenses:Rent');
		await typeAt('  900.50 USD');
		await waitFor(() => expect(Object.values(labels()).join()).toMatch(/rest, .?599\.50/));
		await press('Save');

		await waitFor(() => expect(backend.saved).toHaveLength(1));
		expect(partsOf(id).sort()).toEqual([
			[CHECKING, '-1500'],
			['Expenses:Rent', '900.5'],
			[LOAN, '599.5']
		]);
	});

	it('make a move of it, to another own account', async () => {
		const id = await openPurchase();
		const before = written();
		await change("It's a move");
		if (!written().includes(SAVINGS)) {
			// The spec doesn't say how the account is chosen. The list of suggestions is at hand.
			await waitFor(() => expect(suggested()).not.toEqual([]));
			expect(suggested().join('\n')).not.toMatch(/Groceries|Rent|Checking/);
			await pressWith('mouse', await findSuggestion(/Savings/));
		}
		await waitFor(() => expect(written()).toContain(SAVINGS));
		const after = written();
		expect(after.replace(/Savings {2,}/, 'Savings  ')).toBe(
			before.replace('Expenses:Food:Groceries', SAVINGS)
		);
		await undo();
		expect(written(), 'one undo').toBe(before);

		await fireEvent.keyDown(editor(), { key: 'y', ctrlKey: true });
		expect(written()).toBe(after);
		await press('Save');
		await waitFor(() => expect(transactions.get(id).kind).toBe('move'));
	});

	it('change the mark, and nothing else', async () => {
		await openPurchase();
		const before = written();
		await change('Mark as reviewed');
		expect(written()).toBe(before.replace(' ! ', ' * '));
		expect(document.body, 'the focus is not lost').not.toHaveFocus();

		await change('Mark to review');
		expect(written()).toBe(before);
		await waitFor(() => expect(button('Mark to review')).toBeNull());
		expect(document.body).not.toHaveFocus();
	});

	it('mark one that has no mark', async () => {
		const text = `2026-12-05 Big Store\n    Expenses:Rent  5.00 USD\n    ${CHECKING}`;
		const id = await openOne(text);
		const mark = () => button('Mark to review') ?? button('Mark as reviewed');
		await waitFor(() => expect(mark()).toBeEnabled());
		await click(mark()!);
		await settle();
		await press('Save');
		await waitFor(() => expect(transactions.get(id).review).not.toBeNull());
		expect(transactions.get(id).payee).toBe('Big Store');
	});

	it('put the cursor where the note goes', async () => {
		const id = await openOne(NO_NOTE);
		await change('Add a note');
		expect(editor()).toHaveFocus();
		await typeAt('for the party');
		await press('Save');

		await waitFor(() => expect(transactions.get(id).note).toBe('for the party'));
		expect(transactions.get(id)).toMatchObject({ payee: 'Big Store', review: 'to_review' });
	});

	it('wait for the next answer when the text has changed since', async () => {
		const id = await openPurchase();
		const release = backend.hold('POST', /\/entries\/read$/);
		await rewrite('weekly shop', 'weekly shop\n    ; a line more');
		const before = written();
		const pressed = button('Add a split');
		if (pressed) await click(pressed);
		await settle();
		expect(written(), 'the lines are other ones now').toBe(before);

		release();
		await waitFor(() => expect(transactions.asked).toContain(before));
		await settle();
		if (written() === before) await change('Add a split');
		await typeName('Expenses:Household');
		await typeAt('  20.00 USD');
		await press('Save');
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		expect(partsOf(id).sort()).toEqual([
			[CHECKING, '-84.2'],
			['Expenses:Food:Groceries', '64.2'],
			['Expenses:Household', '20']
		]);
		for (const comment of ['a line more', 'with the coupon', 'receipt in the drawer']) {
			expect(transactions.textOf(id)).toContain(comment);
		}
	});
});
