import { fireEvent, screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	field,
	findAlert,
	findField,
	CHANGED,
	open,
	press,
	settle,
	textOf,
	transactions
} from '../accounts/testing/harness';
import {
	addBooks,
	backInList,
	click,
	detailsOf,
	editor,
	fill,
	openText,
	rewrite,
	search,
	WHOLE_FOODS,
	written
} from './testing/helpers';

const NOTICE = "This isn't saved yet";
const LIST = '/transactions';
const FORM = '/transactions/new';

const noEditor = () => waitFor(() => expect(screen.queryByLabelText('hledger text')).toBeNull());
const said = () => textOf(document.body).includes(NOTICE);

/** Opens a page in the app, with everything that is around it. */
async function visit(path: string): Promise<void> {
	await open(path, true);
	await settle();
}

/** Whether the browser asks before it closes the tab. */
function asksBeforeClosing(): boolean {
	return !window.dispatchEvent(new Event('beforeunload', { cancelable: true }));
}

/** Opens a transaction and changes its text, without saving. */
async function start() {
	const { wholeFoods: id } = addBooks();
	await visit(LIST);
	const before = await openText(WHOLE_FOODS, id);
	expect(said()).toBe(false);
	await rewrite('84.20', '48.20');
	return { id, before, typed: written() };
}

/** Opens its row again, and waits for its text. */
async function reopen(): Promise<void> {
	await screen.findByRole('button', { name: `Details of ${WHOLE_FOODS}` });
	if (!screen.queryByLabelText('hledger text')) await click(detailsOf(WHOLE_FOODS));
	await waitFor(() => expect(editor()).toBeInTheDocument());
	await settle();
}

describe('a text that is not saved', () => {
	const WAYS = [
		{
			what: 'closing its row',
			leave: async () => {
				await click(detailsOf(WHOLE_FOODS));
				await noEditor();
			}
		},
		{
			what: 'a new search',
			leave: async () => {
				await search('rent');
				await noEditor();
				await search('whole');
			}
		},
		{
			what: 'another page',
			leave: async () => {
				await visit('/accounts');
				await visit(LIST);
			}
		},
		{
			what: 'Back',
			leave: async () => {
				await visit(`${LIST}?q=rent`);
				await visit(LIST);
			}
		}
	];

	it.each(WAYS)('is kept after $what', async ({ leave }) => {
		const { id, before, typed } = await start();
		await leave();
		await reopen();
		expect(written()).toBe(typed);
		await waitFor(() => expect(said()).toBe(true));
		expect(transactions.textOf(id)).toBe(before);

		await press('Save');
		await waitFor(() => expect(transactions.textOf(id)).toBe(typed));
		await noEditor();
		await settle();
		await reopen();
		expect(written()).toBe(typed);
		expect(said(), 'it is saved').toBe(false);
	});

	it('is dropped with "Start over"', async () => {
		const { before } = await start();
		await click(detailsOf(WHOLE_FOODS));
		await noEditor();
		await reopen();
		await press('Start over');

		await waitFor(() => expect(written()).toBe(before));
		expect(said()).toBe(false);
		expect(document.body, 'the focus is not lost').not.toHaveFocus();
		await click(detailsOf(WHOLE_FOODS));
		await noEditor();
		await reopen();
		expect(written()).toBe(before);
		expect(said()).toBe(false);
	});

	it('is nothing to keep when it is as it was', async () => {
		const { before } = await start();
		await rewrite('48.20', '84.20');
		await visit('/accounts');
		expect(asksBeforeClosing()).toBe(false);
		await visit(LIST);
		await reopen();
		expect(written()).toBe(before);
		expect(said()).toBe(false);
	});

	it('does not replace a change made elsewhere meanwhile without a word', async () => {
		const { id, before, typed } = await start();
		await visit('/accounts');
		const theirs = before.replace('with the coupon', 'paid twice');
		transactions.edit(id, theirs);
		await visit(LIST);
		await reopen();
		expect(written()).toBe(typed);

		if (!textOf(document.body).includes('paid twice')) {
			await press('Save');
			await findAlert(CHANGED);
			await waitFor(() => expect(textOf(document.body)).toContain('paid twice'));
		}
		expect(transactions.textOf(id)).toBe(theirs);
		expect(written()).toBe(typed);
	});

	it('makes the browser ask before the tab is closed', async () => {
		const { id, typed } = await start();
		expect(asksBeforeClosing()).toBe(true);
		await click(detailsOf(WHOLE_FOODS));
		await noEditor();
		expect(asksBeforeClosing(), 'with its row closed').toBe(true);
		await visit('/accounts');
		expect(asksBeforeClosing(), 'on another page').toBe(true);

		await visit(LIST);
		await reopen();
		await press('Save');
		await waitFor(() => expect(transactions.textOf(id)).toBe(typed));
		await settle();
		expect(asksBeforeClosing(), 'once it is saved').toBe(false);
	});

	it('makes no browser ask when nothing is typed', async () => {
		const { wholeFoods } = addBooks();
		await visit(LIST);
		expect(asksBeforeClosing()).toBe(false);
		await openText(WHOLE_FOODS, wholeFoods);
		expect(asksBeforeClosing()).toBe(false);
	});
});

describe('the form for a transaction that is not added yet', () => {
	const LUNCH = {
		Payee: 'Lunch place',
		Amount: '12.50',
		Account: 'Savings',
		'Category or account': 'Food: Groceries',
		'Note (optional)': 'with Sam'
	};
	const values = () => Object.keys(LUNCH).map((label) => field(label).value);

	async function fillIn(): Promise<string[]> {
		addBooks();
		await visit(FORM);
		await findField('Payee');
		expect(said()).toBe(false);
		expect(asksBeforeClosing()).toBe(false);
		await fill(LUNCH);
		return values();
	}

	it('keeps its fields on other pages, until it is added', async () => {
		const typed = await fillIn();
		await visit('/accounts');
		expect(asksBeforeClosing()).toBe(true);
		await visit(FORM);
		await waitFor(() => expect(values()).toEqual(typed));
		expect(said()).toBe(true);

		await fireEvent.click(screen.getByRole('button', { name: 'Add' }));
		await backInList();
		expect(transactions.all.at(-1)).toMatchObject({ payee: 'Lunch place', note: 'with Sam' });
		expect(asksBeforeClosing()).toBe(false);
		await visit(FORM);
		expect(field('Payee')).toHaveValue('');
		expect(said()).toBe(false);
	});

	it('is emptied with "Start over"', async () => {
		await fillIn();
		await visit('/accounts');
		await visit(FORM);
		await press('Start over');

		await waitFor(() => expect(field('Payee')).toHaveValue(''));
		for (const label of ['Amount', 'Note (optional)']) expect(field(label)).toHaveValue('');
		expect(said()).toBe(false);
		expect(asksBeforeClosing()).toBe(false);
	});
});
