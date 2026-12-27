import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import { textIn } from '$lib/ui/testing/editor';
import {
	backend,
	CHANGED,
	choose,
	findAlert,
	press,
	settle,
	statusText,
	textOf,
	transactions
} from '../accounts/testing/harness';
import { UNBALANCED } from './testing/fake-transactions';
import {
	addAccounts,
	addBooks,
	askToDelete,
	click,
	detailsOf,
	editor,
	expectMoney,
	HARDWARE,
	inBooks,
	listed,
	MARKET,
	markIn,
	openList,
	openText,
	picker,
	pressWith,
	RENT,
	row,
	WHOLE_FOODS,
	withoutId,
	words,
	write,
	written
} from './testing/helpers';

const LABEL = 'hledger text';

const pageText = () => textOf(document.body);

describe('the lines of a split', () => {
	const who = 'Big Store, Dec 5';
	const group = () => detailsOf(who).closest<HTMLElement>('tbody, [role="rowgroup"]')!;
	const lines = () => within(group()).getAllByRole('row');

	async function purchase() {
		addBooks();
		const id = transactions.add(
			[
				'2026-12-05 ! Big Store | for the party',
				'    Expenses:Clothes  20.105 USD',
				'    Expenses:Household  -3.25 USD',
				'    Assets:Ally Bank:Checking',
				'    Expenses:Clothes  7.80 USD'
			].join('\n')
		);
		await openList();
		return id;
	}

	it('shows each part in order, including a refund and a second purchase in one category', async () => {
		await purchase();
		expect(listed()).toEqual([RENT, HARDWARE, who, WHOLE_FOODS, MARKET]);
		const parts = lines().map(textOf);
		expect(parts).toHaveLength(3);
		for (const [part, category, amount] of [
			[parts[0]!, 'Clothes', '−20.105'],
			[parts[1]!, 'Household', '3.25'],
			[parts[2]!, 'Clothes', '−7.80']
		] as const) {
			for (const field of ['Dec 5', 'Big Store', 'Checking', category])
				expect(part).toContain(field);
			expectMoney(part, amount);
		}
		expect(textOf(group())).toMatch(/Split\W+3\b/);
		expect(textOf(group()).match(/for the party/g)).toHaveLength(1);
		expect(within(group()).getByRole('button', { name: 'Mark as reviewed' })).toBeEnabled();

		detailsOf(who).focus();
		await fireEvent.mouseOver(lines()[1]!);
		expect(textOf(group())).not.toContain('24.655');
	});

	it('keeps both parts when the category is the same throughout', async () => {
		addAccounts();
		transactions.add(
			[
				'2026-12-05 * Big Store',
				'    Expenses:Clothes  6.20 USD',
				'    Expenses:Clothes  8.75 USD',
				'    Assets:Ally Bank:Checking'
			].join('\n')
		);
		await openList();
		expect(lines()).toHaveLength(2);
		expectMoney(textOf(lines()[0]!), '−6.20');
		expectMoney(textOf(lines()[1]!), '−8.75');
		expect(within(group()).queryByRole('combobox')).toBeNull();
	});

	it('opens the same transaction from different lines and shows the total only while open', async () => {
		const id = await purchase();
		for (const part of [0, 2]) {
			await pressWith('touch', within(group()).getAllByText('Big Store')[part]!);
			await waitFor(() => expect(written()).toBe(inBooks(id)));
			expect(detailsOf(who)).toHaveAttribute('aria-expanded', 'true');
			expect(group()).toContainElement(editor());
			expect(textOf(group())).toContain('−$24.655');

			await click(within(lines()[1]!).getByText('Household'));
			expect(detailsOf(who)).toHaveAttribute('aria-expanded', 'false');
			expect(screen.queryByLabelText(LABEL)).toBeNull();
			expect(textOf(group())).not.toContain('24.655');
		}
		expect(backend.saved).toEqual([]);
	});
});

describe('clicking a transaction', () => {
	const payee = () => within(row(WHOLE_FOODS)).getByText('Whole Foods');

	it('toggles its details from the body and leaves clicks in the editor alone', async () => {
		const { wholeFoods } = addBooks();
		await openList();
		await pressWith('mouse', payee());
		await waitFor(() => expect(written()).toBe(inBooks(wholeFoods)));
		expect(detailsOf(WHOLE_FOODS)).toHaveAttribute('aria-expanded', 'true');
		await fireEvent.click(editor());
		expect(written()).toBe(inBooks(wholeFoods));
		await pressWith('mouse', payee());
		expect(detailsOf(WHOLE_FOODS)).toHaveAttribute('aria-expanded', 'false');
		expect(screen.queryByLabelText(LABEL)).toBeNull();
		expect(backend.saved).toEqual([]);
	});

	it('leaves the picker, review and Details buttons to do their own jobs', async () => {
		const { wholeFoods } = addBooks();
		await openList();
		await click(picker(WHOLE_FOODS));
		expect(detailsOf(WHOLE_FOODS)).toHaveAttribute('aria-expanded', 'false');
		expect(screen.queryByLabelText(LABEL)).toBeNull();
		expect(backend.sent).toEqual([]);

		await click(markIn(WHOLE_FOODS));
		await screen.findByRole('link', { name: '2 to review' });
		expect(transactions.get(wholeFoods).review).toBe('reviewed');
		expect(detailsOf(WHOLE_FOODS)).toHaveAttribute('aria-expanded', 'false');
		expect(screen.queryByLabelText(LABEL)).toBeNull();
		await openText(WHOLE_FOODS, wholeFoods);
		await click(detailsOf(WHOLE_FOODS));
		expect(screen.queryByLabelText(LABEL)).toBeNull();
		expect(backend.saved).toHaveLength(1);
	});

	it('does not open details when selecting text', async () => {
		addBooks();
		await openList();
		const selection = window.getSelection()!;
		await fireEvent.mouseDown(payee());
		selection.selectAllChildren(payee());
		try {
			expect(selection.toString()).toContain('Whole Foods');
			await fireEvent.mouseUp(payee());
			await fireEvent.click(payee());
			await settle();
			expect(screen.queryByLabelText(LABEL)).toBeNull();
			expect(backend.sent).toEqual([]);
		} finally {
			selection.removeAllRanges();
		}
	});
});

describe('the details of a transaction', () => {
	it('show every part, the note, where it is in the books, and its text', async () => {
		addBooks();
		const id = transactions.add(
			[
				'2026-12-05 * Big Store | for the party',
				'    Expenses:Food:Groceries  40.00 USD  ; cake',
				'    Expenses:Clothes  44.25 USD  ; hats',
				'    Assets:Ally Bank:Checking'
			].join('\n')
		);
		await openList();
		expect(pageText()).toContain('Clothes');
		expect(pageText()).not.toMatch(/cake|hats|84\.25/);

		await openText('Big Store, Dec 5', id);

		const said = ['Food: Groceries', 'Clothes', 'Checking', 'cake', 'hats', 'for the party'];
		await waitFor(() => {
			for (const part of said) expect(pageText()).toContain(part);
		});
		expect(pageText(), 'the file and the line').toMatch(/2026\.journal\D{1,10}12\b/);
		for (const amount of ['40.00', '44.25', '84.25']) {
			expect(pageText()).toContain(amount);
		}
	});

	it('are those of the row that was opened last, however slow another one is', async () => {
		const { wholeFoods, hardware } = addBooks();
		await openList();
		const release = backend.hold('GET', new RegExp(`/entries/${wholeFoods}$`));
		await fireEvent.click(detailsOf(WHOLE_FOODS));
		await settle();
		await fireEvent.click(detailsOf(HARDWARE));
		await settle();
		release();
		await settle();

		// Either only the second one is open now, or each has a field of its own.
		const values = (await screen.findAllByRole('textbox', { name: LABEL })).map((box) =>
			withoutId(textIn(box))
		);
		const [first, second] = [wholeFoods, hardware].map(inBooks);
		expect(values.length === 1 ? values : [...values].sort()).toEqual(
			values.length === 1 ? [second] : [first, second].sort()
		);
	});
});

describe('editing the text', () => {
	it('replaces the transaction, and shows it in the list', async () => {
		const { wholeFoods } = addBooks();
		await openList();
		const text = await openText(WHOLE_FOODS, wholeFoods);

		await write(text.replace('84.20', '48.20').replace('Whole Foods', 'Corner shop'));
		await press('Save');

		await waitFor(() => expectMoney(words('Corner shop, Dec 1'), '−48.20'));
		expect(transactions.get(wholeFoods)).toMatchObject({ payee: 'Corner shop' });
		expect(inBooks(wholeFoods)).toContain('; receipt in the drawer');
		expect(transactions.all).toHaveLength(4);
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it.each([
		{ why: 'hledger refuses it', reason: UNBALANCED },
		{ why: 'the app is unreachable', reason: "Couldn't reach the app" }
	])('keeps what was typed when $why', async ({ reason }) => {
		const { wholeFoods } = addBooks();
		const before = inBooks(wholeFoods);
		await openList();
		await openText(WHOLE_FOODS, wholeFoods);
		const balanced = before.replace('84.20', '48.20');
		const typed =
			reason === UNBALANCED ? balanced.replace('Checking', 'Checking  -1.00 USD') : balanced;
		backend.offline = reason !== UNBALANCED;
		await write(typed);
		await press('Save');

		await findAlert(reason);
		backend.offline = false;
		await settle();
		expect(written()).toBe(typed);
		expect(inBooks(wholeFoods)).toBe(before);

		await write(balanced);
		await press('Save');
		await waitFor(() => expect(inBooks(wholeFoods)).toBe(balanced));
		await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
	});

	it('does not overwrite a change made since, but shows it next to what was typed', async () => {
		const { wholeFoods } = addBooks();
		await openList();
		const before = await openText(WHOLE_FOODS, wholeFoods);
		const theirs = before.replace('with the coupon', 'paid twice');
		const mine = before.replace('84.20', '48.20');
		transactions.edit(wholeFoods, theirs);
		await write(mine);
		await press('Save');

		await findAlert(CHANGED);
		const shown = () => {
			const typed = [...document.querySelectorAll('textarea')].map(({ value }) => value);
			return [pageText(), ...typed].join('\n');
		};
		await waitFor(() => expect(shown()).toContain('paid twice'));
		expect(written()).toBe(mine);
		expect(inBooks(wholeFoods)).toBe(theirs);

		// Having seen both, someone can still decide for what they typed.
		await press('Save');
		await waitFor(() => expect(inBooks(wholeFoods)).toBe(mine));
	});

	it('says what saving again does for as long as both texts are shown', async () => {
		const AGAIN = 'Saving again keeps what you typed.';
		const NOW = 'In the books now';
		const { wholeFoods } = addBooks();
		await openList();
		const before = await openText(WHOLE_FOODS, wholeFoods);
		transactions.edit(wholeFoods, before.replace('with the coupon', 'paid twice'));
		await write(before.replace('84.20', '48.20'));
		await press('Save');
		await findAlert(CHANGED);
		await waitFor(() => expect(pageText()).toContain(NOW));
		expect(pageText()).toContain(AGAIN);

		const mine = before.replace('84.20', '48.25');
		await write(mine);
		await settle();
		expect(pageText()).toContain(NOW);
		expect(pageText()).toContain(AGAIN);
		// Reading the text, a second after the last key, doesn't take it away either.
		await new Promise((resolve) => setTimeout(resolve, 1500));
		expect(pageText()).toContain(NOW);
		expect(pageText()).toContain(AGAIN);

		await press('Save');
		await waitFor(() => expect(inBooks(wholeFoods)).toBe(mine));
		await settle();
		expect(pageText()).not.toContain(NOW);
		expect(pageText()).not.toContain(AGAIN);
	});

	it('changes nothing when cancelled', async () => {
		const { wholeFoods } = addBooks();
		await openList();
		await openText(WHOLE_FOODS, wholeFoods);
		await write('something else');
		await press('Cancel');
		await waitFor(() => expect(screen.queryByLabelText(LABEL)).toBeNull());

		await openText(WHOLE_FOODS, wholeFoods);
		expect(backend.sent).toEqual([]);
	});

	it('keeps what is typed while another row is saved', async () => {
		const { wholeFoods, hardware } = addBooks();
		await openList();
		await openText(WHOLE_FOODS, wholeFoods);
		await write('half a thought');

		await choose(picker(HARDWARE), 'Rent');
		await waitFor(() => expect(transactions.get(hardware).categories).toEqual(['Expenses:Rent']));
		await screen.findByRole('link', { name: '2 to review' });
		await settle();

		expect(written()).toBe('half a thought');
	});
});

describe('a text that nobody has typed in', () => {
	const NEWER = 'paid twice';

	/** Opens the text, and changes the transaction elsewhere. */
	async function openAndChange() {
		const { wholeFoods: id } = addBooks();
		await openList();
		const before = await openText(WHOLE_FOODS, id);
		const theirs = before.replace('with the coupon', NEWER);
		transactions.edit(id, theirs);
		return { id, before, theirs };
	}

	/** That the field has the text in the books, which is there only once and without a warning. */
	async function expectTakenOver(text: string): Promise<void> {
		await waitFor(() => expect(written()).toBe(text));
		await settle();
		expect(written()).toBe(text);
		expect(screen.queryByRole('alert')).toBeNull();
		expect(screen.queryByText('In the books now')).toBeNull();
	}

	it('is replaced when it changed elsewhere, instead of saved', async () => {
		const { theirs } = await openAndChange();
		await press('Save');

		await expectTakenOver(theirs);
		expect(backend.saved).toEqual([]);
	});

	it('is replaced after a refused delete, once it is kept', async () => {
		const { id, theirs } = await openAndChange();
		await askToDelete();
		await press('Delete');
		await findAlert(CHANGED);
		await press('Keep it');

		await expectTakenOver(theirs);

		const mine = theirs.replace('84.20', '48.20');
		await write(mine);
		await press('Save');
		await waitFor(() => expect(inBooks(id)).toBe(mine));
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it("is replaced after one's own change of the category", async () => {
		const { wholeFoods } = addBooks();
		await openList();
		await openText(WHOLE_FOODS, wholeFoods);
		await choose(picker(WHOLE_FOODS), 'Household');
		await waitFor(() => expect(backend.saved).toHaveLength(1));

		expect(inBooks(wholeFoods)).toContain('Expenses:Household');
		await expectTakenOver(inBooks(wholeFoods));
	});

	it('is replaced when the list loads again for another row', async () => {
		const { theirs } = await openAndChange();
		await choose(picker(HARDWARE), 'Rent');
		await waitFor(() => expect(backend.saved).toHaveLength(1));

		await expectTakenOver(theirs);
	});

	it('is not replaced once something is typed, also after a refused delete', async () => {
		const { id, before, theirs } = await openAndChange();
		const mine = before.replace('84.20', '48.20');
		await write(mine);
		await askToDelete();
		await press('Delete');
		await findAlert(CHANGED);
		await press('Keep it');
		await settle();

		expect(written()).toBe(mine);
		await waitFor(() => expect(pageText()).toContain(NEWER));
		expect(inBooks(id)).toBe(theirs);
	});
});

describe('an error that nobody expected', () => {
	it.each([
		{ what: 'saving', method: 'PUT', act: () => press('Save') },
		{
			what: 'deleting',
			method: 'DELETE',
			act: async () => {
				await askToDelete();
				await press('Delete');
			}
		}
	])('is told in words, with what to do: $what', async ({ method, act }) => {
		const { wholeFoods } = addBooks();
		await openList();
		const before = await openText(WHOLE_FOODS, wholeFoods);
		const typed = before.replace('84.20', '48.20');
		await write(typed);
		backend.failNext(method, /./, undefined, 500); // the server has nothing to say about it
		await act();

		const alert = await screen.findByRole('alert');
		expect(textOf(alert)).toBe(
			"Something went wrong in the app (error 500). Try again. If it happens again, the app's log says why."
		);
		await settle();
		expect(written()).toBe(typed);
		expect(inBooks(wholeFoods)).toBe(before);
	});
});

describe('deleting', () => {
	it('asks first, and then deletes only this one', async () => {
		const { wholeFoods } = addBooks();
		await openList();
		await openText(WHOLE_FOODS, wholeFoods);
		await askToDelete();
		await press('Keep it');
		await waitFor(() => expect(screen.queryByRole('button', { name: 'Keep it' })).toBeNull());
		expect(backend.sent).toEqual([]);

		await askToDelete();
		await press('Delete');

		await waitFor(() => expect(listed()).toHaveLength(3));
		expect(listed()).not.toContain(WHOLE_FOODS);
		expect(transactions.all.map(({ id }) => id)).not.toContain(wholeFoods);
		await screen.findByRole('link', { name: '2 to review' });
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it.each([
		{ why: 'it changed since', reason: CHANGED },
		{ why: 'saving fails', reason: 'The disk is full' }
	])('deletes nothing and says so when $why', async ({ reason }) => {
		const { wholeFoods } = addBooks();
		await openList();
		await openText(WHOLE_FOODS, wholeFoods);
		await askToDelete();
		if (reason === CHANGED) {
			const text = inBooks(wholeFoods);
			transactions.edit(wholeFoods, text.replace('coupon', 'voucher'));
		} else backend.failNext('DELETE', /./, reason);

		await press('Delete');

		await findAlert(reason);
		await settle();
		expect(listed()).toContain(WHOLE_FOODS);
		expect(transactions.all).toHaveLength(4);
		expect(statusText()).not.toMatch(/deleted/i);
	});
});
