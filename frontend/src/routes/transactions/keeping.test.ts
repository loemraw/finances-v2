import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	field,
	findAlert,
	findAlertAsWritten,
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
	askToDelete,
	inBooks,
	backInList,
	click,
	detailsOf,
	editor,
	fill,
	HARDWARE,
	listed,
	markIn,
	openText,
	rewrite,
	row,
	search,
	WHOLE_FOODS,
	written
} from './testing/helpers';

const NOTICE = "This isn't saved yet";
const GONE = "This isn't in your books any more, so your change wasn't saved.";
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
		expect(inBooks(id)).toBe(before);

		await press('Save');
		await waitFor(() => expect(inBooks(id)).toBe(typed));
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
		expect(inBooks(id)).toBe(theirs);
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
		await waitFor(() => expect(inBooks(id)).toBe(typed));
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

describe('a text whose transaction is gone', () => {
	const dismiss = () => screen.queryByRole('button', { name: 'Dismiss' });
	const alerts = () => screen.queryAllByRole('alert').map(textOf);

	const closeRow = async () => {
		await click(detailsOf(WHOLE_FOODS));
		await noEditor();
		expect(within(row(WHOLE_FOODS)).getByText('Not saved')).toBeInTheDocument();
	};
	/** How it goes away, and how the page gets to know. */
	const WAYS = [
		{
			how: 'undone in the history',
			lose: async (id: string) => {
				await visit('/history');
				transactions.drop(id);
				await visit(LIST);
			}
		},
		{
			how: 'deleted in another tab, while another row is saved here',
			lose: async (id: string) => {
				transactions.drop(id);
				await click(markIn(HARDWARE));
				await waitFor(() => expect(backend.saved).toHaveLength(1));
			}
		}
	];
	const ROWS = [
		{ kind: 'a closed', prepare: closeRow },
		{ kind: 'an open', prepare: async () => {} }
	];

	/** That it's said once, with what was typed as it was typed. */
	async function expectNotice(id: string, typed: string): Promise<void> {
		await findAlertAsWritten(typed);
		await settle();
		expect(alerts()).toHaveLength(1);
		const [said] = alerts();
		expect(said).toContain(WHOLE_FOODS);
		expect(said).toContain(GONE);
		expect(said!.indexOf(WHOLE_FOODS)).toBeLessThan(said!.indexOf(GONE));
		expect(said!.indexOf(GONE)).toBeLessThan(said!.indexOf('48.20'));
		expect(said, 'the id is nothing to read').not.toContain(`id:${id}`);
		expect(listed()).not.toContain(WHOLE_FOODS);
		expect(screen.queryByText('Not saved')).toBeNull();
		expect(screen.queryByRole('button', { name: 'Save' })).toBeNull();
	}

	it.each(WAYS.flatMap((way) => ROWS.map((row) => ({ ...way, ...row }))))(
		'is shown until it is dismissed: $how, with $kind row',
		async ({ lose, prepare }) => {
			const { id, typed } = await start();
			await prepare();
			await lose(id);
			await expectNotice(id, typed);

			await visit('/accounts');
			await findAlertAsWritten(typed);
			await visit(LIST);
			await expectNotice(id, typed);
			await click(dismiss()!);
			expect(alerts()).toEqual([]);
			expect(asksBeforeClosing()).toBe(false);
			await visit('/accounts');
			await visit(LIST);
			expect(alerts(), 'it does not come back').toEqual([]);
			expect(textOf(document.body)).not.toContain('48.20');
		}
	);

	it.each(WAYS)('is not mentioned when nothing was typed: $how', async ({ lose }) => {
		const { wholeFoods: id } = addBooks();
		await visit(LIST);
		await openText(WHOLE_FOODS, id);
		await lose(id);

		await waitFor(() => expect(listed()).not.toContain(WHOLE_FOODS));
		await settle();
		expect(alerts()).toEqual([]);
		expect(dismiss()).toBeNull();
	});

	it('is nothing to mention when only spaces were typed', async () => {
		const { wholeFoods: id } = addBooks();
		await visit(LIST);
		await openText(WHOLE_FOODS, id);
		await rewrite('Checking', 'Checking  ');
		await visit('/history');
		transactions.drop(id);
		await visit(LIST);
		await settle();
		expect(listed()).not.toContain(WHOLE_FOODS);
		expect(alerts()).toEqual([]);
		expect(asksBeforeClosing()).toBe(false);
	});

	const CANNOT_SAVE = `${WHOLE_FOODS} isn't in your books any more, so this can't be saved. If it was deleted by mistake, undo that on the History page.`;
	const inDetails = () => {
		const details = screen.getByRole('region', { name: `Details of ${WHOLE_FOODS}` });
		const group = within(details).queryByRole('group', { name: 'Change the text' });
		return within(details)
			.getAllByRole<HTMLButtonElement>('button')
			.filter((button) => !group?.contains(button) && !button.disabled)
			.map(textOf);
	};
	const saveInVain = async () => {
		const { id, typed } = await start();
		transactions.drop(id);
		await press('Save');
		await findAlert(CANNOT_SAVE);
		await settle();
		expect(alerts(), 'said once').toEqual([CANNOT_SAVE]);
		expect(written(), 'to copy it').toBe(typed);
		return { id, typed };
	};

	const deleteInVain = async (id: string) => {
		await askToDelete();
		transactions.drop(id);
		await press('Delete');
		await findAlert(`${WHOLE_FOODS} isn't in your books any more`);
		await settle();
		expect(alerts(), 'said once').toHaveLength(1);
		expect(alerts()[0], 'nobody was saving').not.toMatch(/can't be saved/);
	};
	const close = async () => {
		await click(screen.getByRole('button', { name: 'Close' }));
		await waitFor(() => expect(listed()).not.toContain(WHOLE_FOODS));
		await settle();
		expect(document.body, 'the focus is not lost').not.toHaveFocus();
	};

	it('stays where someone tries to save it, with nothing left but to close it', async () => {
		await saveInVain();
		expect(inDetails()).toEqual(['Close']);
		expect(backend.saved).toEqual([]);
		await fireEvent.keyDown(editor(), { key: 'Enter', ctrlKey: true });
		await settle();
		expect(backend.sent, 'the keyboard saves nothing either').toHaveLength(1);
	});

	it('is shown to someone who goes away without closing it', async () => {
		const { id, typed } = await saveInVain();
		await visit('/accounts');
		await visit(LIST);
		await expectNotice(id, typed);
	});

	it.each([
		{ what: 'saving', find: saveInVain },
		{
			what: 'deleting',
			find: async () => {
				const { id, typed } = await start();
				await deleteInVain(id);
				expect(inDetails()).toEqual(['Close']);
				expect(written(), 'to copy it').toBe(typed);
				return { id, typed };
			}
		}
	])('is shown after "Close", when $what found out', async ({ find }) => {
		const { id, typed } = await find();
		await close();
		await expectNotice(id, typed);
		await click(dismiss()!);
		expect(alerts()).toEqual([]);
		expect(asksBeforeClosing()).toBe(false);
	});

	it.each([
		{
			what: 'saving',
			find: async (id: string) => {
				transactions.drop(id);
				await press('Save');
				await findAlert(CANNOT_SAVE);
				await settle();
			}
		},
		{ what: 'deleting', find: deleteInVain }
	])('is nothing to mention after "Close" if nothing was typed: $what', async ({ find }) => {
		const { wholeFoods: id } = addBooks();
		await visit(LIST);
		await openText(WHOLE_FOODS, id);
		await find(id);
		expect(inDetails()).toEqual(['Close']);
		await close();
		expect(alerts()).toEqual([]);
		expect(asksBeforeClosing()).toBe(false);
	});

	it('is not called gone when only the search does not find it', async () => {
		await start();
		await closeRow();
		await search('rent');
		await waitFor(() => expect(listed()).not.toContain(WHOLE_FOODS));
		await settle();
		expect(alerts()).toEqual([]);
		expect(asksBeforeClosing()).toBe(true);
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
