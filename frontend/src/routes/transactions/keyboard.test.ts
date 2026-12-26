import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	choose,
	field,
	findAlert,
	findField,
	offersOlder,
	open,
	pathTo,
	pick,
	settle,
	showOlderFromKeyboard,
	submitOf,
	transactions
} from '../accounts/testing/harness';
import {
	addAccounts,
	addBooks,
	click,
	dropDisabledFocus,
	expectCategory,
	fillInCategory,
	goThrough,
	HARDWARE,
	listed,
	MARKET,
	markIn,
	openList,
	picker,
	pressKey,
	RENT,
	row,
	searchBox,
	searched,
	tabTo,
	WHOLE_FOODS
} from './testing/helpers';

const TO_REVIEW = '/transactions?q=status:!';

const categoriesSent = () => backend.sent.map(({ body }) => body.category);

describe('choosing a category with the keyboard', () => {
	async function start() {
		const { wholeFoods: id } = addBooks();
		await openList();
		await goThrough(picker(WHOLE_FOODS), ['Household', 'Rent']);
		await settle();
		expect(backend.sent, 'nothing is saved on the way').toEqual([]);
		return { who: WHOLE_FOODS, id };
	}
	const GROCERIES = { account: 'Expenses:Food:Groceries', name: 'Food: Groceries' };
	const RENTED = { account: 'Expenses:Rent', name: 'Rent' };

	it('saves with Enter, once', async () => {
		const who = await start();
		await pressKey(picker(WHOLE_FOODS), 'Enter');
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
		await tabTo(searchBox());
		await settle();

		expect(categoriesSent()).toEqual(['Expenses:Rent']);
		await expectCategory(who, { ...RENTED, toReview: false });
	});

	it('saves when the picker is left, once', async () => {
		const who = await start();
		await tabTo(searchBox());
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();

		expect(categoriesSent()).toEqual(['Expenses:Rent']);
		await expectCategory(who, { ...RENTED, toReview: false });
		expect(searchBox()).toHaveFocus();
	});

	it('puts back what was there with Escape, and saves nothing', async () => {
		const who = await start();
		await pressKey(picker(WHOLE_FOODS), 'Escape');
		expect(picker(WHOLE_FOODS)).toHaveDisplayValue('Food: Groceries');
		await tabTo(searchBox());
		await settle();

		expect(backend.sent).toEqual([]);
		await expectCategory(who, { ...GROCERIES, toReview: true });
	});

	it('saves nothing when the picker is only passed', async () => {
		addBooks();
		await openList();
		await tabTo(picker(WHOLE_FOODS));
		await tabTo(picker(MARKET));
		await pressKey(picker(MARKET), 'Escape');
		await tabTo(searchBox());
		await settle();

		expect(backend.sent).toEqual([]);
	});

	it('goes back to what is in the books when saving fails', async () => {
		const who = await start();
		backend.failNext('PATCH', /./, 'The disk is full');
		await pressKey(picker(WHOLE_FOODS), 'Enter');

		await findAlert('The disk is full');
		await settle();
		await expectCategory(who, { ...GROCERIES, toReview: true });
		await tabTo(searchBox());
		await settle();
		expect(backend.sent, 'it is not tried again').toHaveLength(1);
	});

	it('asks for a name after Enter at "Something new…"', async () => {
		addBooks();
		await openList();
		await goThrough(picker(WHOLE_FOODS), ['Household', 'Rent', 'Something new…']);
		await pressKey(picker(WHOLE_FOODS), 'Enter');

		await findField('Name');
		expect(backend.sent).toEqual([]);
	});

	it('saves at once what is chosen in a list that a key has opened, as on a Mac', async () => {
		addBooks();
		await openList();
		picker(WHOLE_FOODS).focus();
		// The list gets the other keys, so the page doesn't even hear this one let go.
		await fireEvent.keyDown(picker(WHOLE_FOODS), { key: 'ArrowDown' });
		await new Promise((resolve) => setTimeout(resolve, 600)); // someone looks for it
		within(picker(WHOLE_FOODS)).getByRole<HTMLOptionElement>('option', { name: 'Rent' }).selected =
			true;
		await fireEvent.input(picker(WHOLE_FOODS));
		await fireEvent.change(picker(WHOLE_FOODS));

		await waitFor(() => expect(categoriesSent()).toEqual(['Expenses:Rent']));
		await tabTo(searchBox());
		await settle();
		expect(backend.sent).toHaveLength(1);
	});

	it('does not keep a choice with the mouse waiting, not even after some keys', async () => {
		await start();
		await choose(picker(WHOLE_FOODS), 'Household');
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await tabTo(searchBox());
		await settle();

		expect(categoriesSent()).toEqual(['Expenses:Household']);
	});
});

describe('where the focus goes', () => {
	const heading = () => screen.getByRole('heading', { level: 1, name: 'Transactions' });

	interface Save {
		what: string;
		act: () => Promise<unknown>;
		/** What has the focus when saving fails. */
		stays: () => HTMLElement;
	}
	const newCategory = () => field('Name').closest('form')!;
	const SAVES: Save[] = [
		{
			what: 'a category',
			act: () => choose(picker(WHOLE_FOODS), 'Household'),
			stays: () => picker(WHOLE_FOODS)
		},
		{
			what: 'a category with Enter',
			act: async () => {
				await goThrough(picker(WHOLE_FOODS), ['Household']);
				await pressKey(picker(WHOLE_FOODS), 'Enter');
			},
			stays: () => picker(WHOLE_FOODS)
		},
		{ what: 'a mark', act: () => click(markIn(WHOLE_FOODS)), stays: () => markIn(WHOLE_FOODS) },
		{
			what: 'a new category',
			act: async () => {
				await choose(picker(WHOLE_FOODS), 'Something new…');
				await click(submitOf(await fillInCategory('Snacks', 'Money out')));
			},
			stays: newCategory
		}
	];

	/** Saves, with a moment while it is running in which the focus may be moved. */
	async function save(act: () => Promise<unknown>, meanwhile = () => {}): Promise<void> {
		const release = backend.hold('PATCH', /./);
		await act();
		await waitFor(() => expect(backend.sent).toHaveLength(1));
		await settle();
		dropDisabledFocus();
		meanwhile();
		release();
		await settle();
		dropDisabledFocus();
	}

	const hasFocus = (element: HTMLElement) => element.contains(document.activeElement);

	it.each(SAVES)('goes to the next picker in "To review": $what', async ({ act }) => {
		addBooks();
		transactions.add(
			'2026-11-01 ! Kiosk\n    Expenses:Household  3.00 USD\n    Assets:Ally Bank:Checking'
		);
		await openList(TO_REVIEW);
		await save(act);

		await waitFor(() => expect(listed()).toEqual([HARDWARE, MARKET, 'Kiosk, Nov 1']));
		await waitFor(() => expect(picker(MARKET)).toHaveFocus());
	});

	it('does not get lost when the next one is a split, which has no picker', async () => {
		addBooks();
		transactions.add(
			[
				'2026-11-20 ! Big Store',
				'    Expenses:Food:Groceries  40.00 USD',
				'    Expenses:Household  44.25 USD',
				'    Assets:Ally Bank:Checking'
			].join('\n')
		);
		await openList(TO_REVIEW);
		await save(() => choose(picker(WHOLE_FOODS), 'Household'));

		await waitFor(() => expect(listed()).toEqual([HARDWARE, 'Big Store, Nov 20', MARKET]));
		// The split has something to press, and the one after it has the next picker.
		const next = [row('Big Store, Nov 20'), row(MARKET)];
		await waitFor(() => expect(next.some(hasFocus)).toBe(true));
	});

	it('does not get lost after the last one in "To review"', async () => {
		addBooks();
		await openList(TO_REVIEW);
		await save(() => choose(picker(MARKET), 'Household'));

		await waitFor(() => expect(listed()).toEqual([HARDWARE, WHOLE_FOODS]));
		await waitFor(() => expect(document.body).not.toHaveFocus());
	});

	it.each(SAVES)('stays in the row otherwise: $what', async ({ act }) => {
		addBooks();
		await openList();
		await save(act);

		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await waitFor(() => expect(hasFocus(row(WHOLE_FOODS))).toBe(true));
	});

	it.each(SAVES.flatMap((save) => ['/transactions', TO_REVIEW].map((path) => ({ ...save, path }))))(
		'stays when saving fails: $what, at $path',
		async ({ act, stays, path }) => {
			addBooks();
			await openList(path);
			backend.failNext('PATCH', /./, 'The disk is full');
			await save(act);

			await findAlert('The disk is full');
			await waitFor(() => expect(hasFocus(stays())).toBe(true));
		}
	);

	it.each(['/transactions', TO_REVIEW])(
		'stays where someone went while it was saving, at %s',
		async (path) => {
			addBooks();
			await openList(path);
			await save(
				() => choose(picker(WHOLE_FOODS), 'Household'),
				() => picker(HARDWARE).focus()
			);
			await waitFor(() => expect(backend.saved).toHaveLength(1));
			await settle();
			expect(picker(HARDWARE)).toHaveFocus();
		}
	);

	it('goes to the first of the older ones, also when there are more', async () => {
		addAccounts();
		for (let number = 1; number <= 201; number++) {
			transactions.add(
				`2026-12-01 * Kiosk ${number}.\n    Expenses:Household  1.00 USD\n    Assets:Ally Bank:Checking`
			);
		}
		await openList();
		await showOlderFromKeyboard();
		// Asking for each row by its role takes long with so many.
		const count = () => document.querySelectorAll('[aria-label^="Details of "]').length;
		await waitFor(() => expect(count()).toBe(200));
		await settle();

		const focused = document.activeElement?.closest('tr');
		expect(focused, 'a row').toBeTruthy();
		expect(focused).toHaveTextContent('Kiosk 101.');
		expect(offersOlder()).toBe(true);
	});

	it('goes to the heading after "3 to review"', async () => {
		addBooks();
		await openList();
		await pick('3 to review');

		expect(searched()).toBe('status:!');
		await waitFor(() => expect(heading()).toHaveFocus());
	});

	it('goes to the heading after "All activity"', async () => {
		addBooks();
		await open(pathTo('Assets:Ally Bank:Checking'), true);
		await pick('All activity');

		await waitFor(() => expect(listed()).toContain(RENT));
		await waitFor(() => expect(heading()).toHaveFocus());
	});

	it('stays in the search box after a search', async () => {
		addBooks();
		await openList();
		searchBox().focus();
		await fireEvent.input(searchBox(), { target: { value: 'rent' } });
		await fireEvent.submit(searchBox().form!);
		await waitFor(() => expect(listed()).toEqual([RENT]));
		await settle();

		expect(searchBox()).toHaveFocus();
	});
});
