import { fireEvent, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import { clickIn, goToEndOf, seenIn, select, selectedIn } from '$lib/ui/testing/editor';
import { press, transactions } from '../accounts/testing/harness';
import {
	addBooks,
	editor,
	labels,
	openList,
	openText,
	pressKey,
	RENT,
	typeAt,
	WHOLE_FOODS,
	write,
	written
} from './testing/helpers';

const GROCERIES = 'Expenses:Food:Groceries';
const CHECKING = 'Assets:Ally Bank:Checking';

async function openPurchase(): Promise<string> {
	const { wholeFoods } = addBooks();
	await openList();
	await openText(WHOLE_FOODS, wholeFoods);
	await waitFor(() => expect(labels()).not.toEqual({}));
	return wholeFoods;
}

async function save(id: string, before: string): Promise<string> {
	await press('Save');
	await waitFor(() => expect(transactions.textOf(id)).not.toBe(before));
	return transactions.textOf(id);
}

describe('a double click', () => {
	it.each([
		{ what: 'a payee', words: 'Whole Foods', at: [1, 7] },
		{ what: 'an account', words: GROCERIES, at: [2, 10, 20] },
		{ what: 'an account with a space', words: CHECKING, at: [3, 9, 13, 20] },
		{ what: 'an amount', words: '84.20', at: [0, 1, 3, 4] }
	])('selects all of $what, wherever in it', async ({ words, at }) => {
		await openPurchase();
		for (const place of at) {
			await clickIn(editor(), words, place, 2);
			expect(selectedIn(editor()), `${place} letters into it`).toBe(words);
		}
	});

	async function openCheck(): Promise<string> {
		const { rent } = addBooks();
		transactions.edit(
			rent,
			`2026-12-20 * Rent\n    Expenses:Rent\n    ${CHECKING}  -1,500.00 USD  ; by check`
		);
		await openList();
		await openText(RENT, rent);
		return rent;
	}

	it('selects an amount with its commas, but without its minus', async () => {
		await openCheck();
		for (const place of [1, 2, 5, 8]) {
			await clickIn(editor(), '-1,500.00', place, 2);
			expect(selectedIn(editor()), `${place} letters into it`).toBe('1,500.00');
		}
	});

	it('is enough to type another amount that is still money out', async () => {
		const id = await openCheck();
		const before = transactions.textOf(id);
		await clickIn(editor(), '-1,500.00', 3, 2);
		await typeAt('1450');
		expect(written()).toContain(`${CHECKING}  -1450 USD  ; by check`);
		await save(id, before);
		expect(transactions.get(id)).toMatchObject({
			kind: 'spending',
			change: [{ asset: 'USD', quantity: '-1450' }]
		});
	});

	it('is enough to type another amount', async () => {
		const id = await openPurchase();
		const before = transactions.textOf(id);
		await clickIn(editor(), '84.20', 1, 2);
		await typeAt('12.5');
		expect(written()).toContain(`${GROCERIES}  12.5 USD  ; with the coupon\n`);
		await save(id, before);
		expect(transactions.get(id).change).toEqual([{ asset: 'USD', quantity: '-12.5' }]);
	});
});

describe('a whole line', () => {
	it.each([1, 2, 3, 4])('is selected without its line break: line %i', async (number) => {
		await openPurchase();
		const lines = written().split('\n');
		const line = lines[number - 1]!;
		await clickIn(editor(), line.trim(), 6, 3);
		expect(selectedIn(editor())).not.toContain('\n');
		expect(selectedIn(editor())).toContain(line.trim());

		const other = number === 1 ? '2026-12-02 * Other' : '    ; another line';
		await typeAt(other);
		expect(written().split('\n')).toEqual(lines.with(number - 1, other));
	});
});

describe("the transaction's id", () => {
	const HEADER = '2026-12-01 ! Whole Foods | weekly shop';

	/** The first line of what was saved, once it's sure that the id is there, and only there. */
	function headerOf(id: string): string {
		const [first = '', ...rest] = transactions.textOf(id).split('\n');
		expect(rest.join('\n')).not.toContain('id:');
		expect(first.split('id:')).toHaveLength(2);
		expect(first).toMatch(new RegExp(`id:${id}$`));
		return first.replace(/\s*[;,]\s*id:t\d+$/, '');
	}

	it('is not shown', async () => {
		await openPurchase();
		expect(seenIn(editor())[0]!.trimEnd()).toBe(HEADER);
		expect(document.body).not.toHaveTextContent(/id:t\d/);
	});

	const ENDS = [
		{ where: 'at the end of the line', go: () => goToEndOf(editor(), 1) },
		{
			where: 'right behind the note',
			go: () => select(editor(), 'weekly shop', 'weekly shop'.length)
		}
	];
	it.each(ENDS)('is not typed into $where', async ({ go }) => {
		const id = await openPurchase();
		const before = transactions.textOf(id);
		go();
		await typeAt(' for two');
		expect(seenIn(editor())[0]!.trimEnd()).toBe(`${HEADER} for two`);
		await save(id, before);
		expect(headerOf(id)).toBe(`${HEADER} for two`);
		expect(transactions.get(id).note).toBe('weekly shop for two');
	});

	it.each(ENDS)('is not deleted with Backspace $where', async ({ go }) => {
		const id = await openPurchase();
		const before = transactions.textOf(id);
		go();
		await fireEvent.keyDown(editor(), { key: 'Backspace', keyCode: 8 });
		expect(seenIn(editor())[0]!.trimEnd()).toBe(HEADER.slice(0, -1));
		await save(id, before);
		expect(headerOf(id)).toBe(HEADER.slice(0, -1));
	});

	it.each(ENDS)('stays in the first line after Enter $where', async ({ go }) => {
		const id = await openPurchase();
		const before = transactions.textOf(id);
		go();
		await pressKey(editor(), 'Enter');
		await typeAt('; for two');
		expect(written().split('\n').slice(0, 2)).toEqual([HEADER, '    ; for two']);
		await save(id, before);
		expect(headerOf(id)).toBe(HEADER);
	});

	it('is typed behind a comment there, not into it', async () => {
		addBooks();
		const id = transactions.add(
			`2026-12-05 * Big Store  ; birthday\n    Expenses:Rent  5.00 USD\n    ${CHECKING}`
		);
		await openList();
		await openText('Big Store, Dec 5', id);
		const before = transactions.textOf(id);
		goToEndOf(editor(), 1);
		await typeAt(' party');
		await save(id, before);
		expect(headerOf(id)).toBe('2026-12-05 * Big Store  ; birthday party');
	});

	it('survives when all of the text is typed over', async () => {
		const id = await openPurchase();
		const before = transactions.textOf(id);
		const other = `2026-12-02 * Bakery\n    Expenses:Food:Groceries  4.00 USD\n    ${CHECKING}`;
		await write(other);
		expect(written()).toBe(other);
		await save(id, before);
		expect(headerOf(id)).toBe('2026-12-02 * Bakery');
		expect(transactions.all).toHaveLength(4);
	});
});
