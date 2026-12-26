import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	CHANGED,
	choose,
	field,
	findAlert,
	noField,
	optionsOf,
	press,
	settle,
	statusText,
	submitOf,
	transactions
} from '../accounts/testing/harness';
import { COUNT_IS_OFF } from './testing/fake-transactions';
import {
	addBooks,
	chooseIn,
	expectCategory,
	fillInCategory,
	groupsOf,
	HARDWARE,
	listed,
	MARKET,
	openList,
	picker,
	RENT,
	row,
	search,
	searched,
	WHOLE_FOODS,
	words
} from './testing/helpers';

const GROCERIES = { account: 'Expenses:Food:Groceries', name: 'Food: Groceries' };
const HOUSEHOLD = { account: 'Expenses:Household', name: 'Household' };

const markIn = (who: string) =>
	within(row(who)).getByRole<HTMLButtonElement>('button', { name: 'Mark as reviewed' });

const toReview = (count: number) => screen.findByRole('link', { name: `${count} to review` });

describe('the category of a transaction', () => {
	it('is changed in its row, which also marks it as reviewed', async () => {
		const { wholeFoods, market } = addBooks();
		const before = transactions.textOf(wholeFoods);
		transactions.declare('Expenses:Travel', 'Income:Salary');
		await openList();
		expect(groupsOf(picker(WHOLE_FOODS))).toEqual({
			'Money out': ['Food: Groceries', 'Household', 'Rent', 'Travel'],
			'Money in': ['Salary']
		});
		expect(optionsOf(picker(WHOLE_FOODS)).at(-1)).toBe('Something new…');

		await choose(picker(WHOLE_FOODS), 'Household');
		await toReview(2);

		const who = { who: WHOLE_FOODS, id: wholeFoods };
		await expectCategory(who, { ...HOUSEHOLD, toReview: false });
		expect(transactions.textOf(wholeFoods)).toBe(
			before.replace(' ! ', ' * ').replace('Expenses:Food:Groceries', 'Expenses:Household')
		);
		await expectCategory({ who: MARKET, id: market }, { ...GROCERIES, toReview: true });
		expect(backend.saved, 'one change to undo').toHaveLength(1);
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('is the right one of two that are called the same', async () => {
		const { wholeFoods, market } = addBooks();
		transactions.declare('Expenses:Gifts', 'Income:Gifts');
		await openList();
		await chooseIn(picker(WHOLE_FOODS), 'Money in', 'Gifts');
		await toReview(2);
		await chooseIn(picker(MARKET), 'Money out', 'Gifts');
		await toReview(1);
		await settle();

		for (const [who, id, account, group] of [
			[WHOLE_FOODS, wholeFoods, 'Income:Gifts', 'Money in'],
			[MARKET, market, 'Expenses:Gifts', 'Money out']
		] as const) {
			await expectCategory({ who, id }, { account, name: 'Gifts', toReview: false });
			const chosen = picker(who).selectedOptions[0]!.closest('optgroup');
			expect(chosen, who).toHaveAccessibleName(group);
		}
	});

	it('can be something new, whose name stays when saving it fails', async () => {
		const { wholeFoods } = addBooks();
		await openList();
		await choose(picker(WHOLE_FOODS), 'Something new…');
		const form = await fillInCategory('Side jobs', 'Money in');
		expect(backend.sent).toEqual([]);
		backend.failNext('PATCH', /./, 'The disk is full');

		await fireEvent.click(submitOf(form));
		await findAlert('The disk is full');
		expect(field('Name')).toHaveValue('Side jobs');
		await waitFor(() => expect(submitOf(field('Name').closest('form')!)).toBeEnabled());
		await fireEvent.click(submitOf(field('Name').closest('form')!));

		await waitFor(() => expect(noField('Name')).toBe(true));
		await expectCategory(
			{ who: WHOLE_FOODS, id: wholeFoods },
			{ account: 'Income:Side jobs', name: 'Side jobs', toReview: false }
		);
		await waitFor(() => expect(groupsOf(picker(MARKET))['Money in']).toEqual(['Side jobs']));
	});

	it('is what it was after giving up on something new', async () => {
		const { wholeFoods } = addBooks();
		await openList();
		await choose(picker(WHOLE_FOODS), 'Something new…');
		await press('Cancel', await fillInCategory('Snacks', 'Money out'));

		await waitFor(() => expect(noField('Name')).toBe(true));
		await expectCategory({ who: WHOLE_FOODS, id: wholeFoods }, { ...GROCERIES, toReview: true });
		expect(backend.sent).toEqual([]);
	});

	it('is the last one picked, or the page says otherwise', async () => {
		const { wholeFoods } = addBooks();
		await openList();
		const release = backend.hold('PATCH', /./);
		await choose(picker(WHOLE_FOODS), 'Household');
		await waitFor(() => expect(backend.sent).toHaveLength(1));

		const isPickedAgain = !picker(WHOLE_FOODS).disabled;
		if (isPickedAgain) await choose(picker(WHOLE_FOODS), 'Rent');
		release();
		await settle();

		const [category] = transactions.get(wholeFoods).categories;
		expect(picker(WHOLE_FOODS)).toHaveDisplayValue(category!.replace('Expenses:', ''));
		if (isPickedAgain && category !== 'Expenses:Rent') {
			expect(screen.getByRole('alert')).toBeVisible();
		}
	});
});

describe('a change that is not saved', () => {
	const PICK = { what: 'a category', act: () => choose(picker(WHOLE_FOODS), 'Household') };
	const MARK = { what: 'a mark', act: () => fireEvent.click(markIn(WHOLE_FOODS)) };

	it.each([
		{ ...PICK, why: 'saving fails', reason: 'The disk is full' },
		{ ...PICK, why: 'the app is unreachable', reason: "Couldn't reach the app" },
		{ ...PICK, why: 'it changed elsewhere meanwhile', reason: CHANGED },
		{ ...MARK, why: 'saving fails', reason: 'The disk is full' }
	])('does not look saved: $what, when $why', async ({ act, reason }) => {
		const { wholeFoods } = addBooks();
		await openList();
		const release = backend.hold('PATCH', /./);
		await act();
		await waitFor(() => expect(backend.sent).toHaveLength(1));

		if (reason === 'The disk is full') backend.failNext('PATCH', /./, reason);
		else if (reason === CHANGED) {
			const text = transactions.textOf(wholeFoods);
			transactions.edit(wholeFoods, text.replace('coupon', 'voucher'));
		} else backend.offline = true;
		release();

		await findAlert(reason);
		backend.offline = false;
		await settle();
		await expectCategory({ who: WHOLE_FOODS, id: wholeFoods }, { ...GROCERIES, toReview: true });
		await toReview(3);
		expect(backend.saved).toEqual([]);
	});
});

describe('two changes at once', () => {
	it('each end up in their own row, whichever is answered first', async () => {
		const { wholeFoods, hardware } = addBooks();
		await openList();
		const releaseFirst = backend.hold('PATCH', new RegExp(`/${wholeFoods}$`));
		const releaseSecond = backend.hold('PATCH', new RegExp(`/${hardware}$`));

		await choose(picker(WHOLE_FOODS), 'Household');
		await waitFor(() => expect(backend.sent).toHaveLength(1));
		expect(picker(HARDWARE), 'other rows need not wait').toBeEnabled();
		await choose(picker(HARDWARE), 'Rent');
		await waitFor(() => expect(backend.sent).toHaveLength(2));
		releaseSecond();
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
		backend.failNext('PATCH', /./, 'The disk is full');
		releaseFirst();
		await findAlert('The disk is full');
		await settle();

		await expectCategory({ who: WHOLE_FOODS, id: wholeFoods }, { ...GROCERIES, toReview: true });
		await expectCategory(
			{ who: HARDWARE, id: hardware },
			{ account: 'Expenses:Rent', name: 'Rent', toReview: false }
		);
		await toReview(2);
	});

	it('do not bring back what was listed before a new search', async () => {
		addBooks();
		await openList();
		const release = backend.hold('PATCH', /./);
		await choose(picker(WHOLE_FOODS), 'Household');
		await waitFor(() => expect(backend.sent).toHaveLength(1));

		await search('rent');
		await waitFor(() => expect(listed()).toEqual([RENT]));
		release();
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();

		expect(listed()).toEqual([RENT]);
		expect(searched()).toBe('rent');
		await toReview(2);
	});
});

describe('marking as reviewed', () => {
	it('is one button for a transaction that is already right', async () => {
		const { wholeFoods } = addBooks();
		await openList();
		expect(within(row(RENT)).queryByRole('button', { name: 'Mark as reviewed' })).toBeNull();

		await fireEvent.click(markIn(WHOLE_FOODS));
		await toReview(2);

		await expectCategory({ who: WHOLE_FOODS, id: wholeFoods }, { ...GROCERIES, toReview: false });
		expect(within(row(WHOLE_FOODS)).queryByRole('button', { name: 'Mark as reviewed' })).toBeNull();
	});

	it('marks all that the search shows, as one change', async () => {
		const { wholeFoods, market, hardware } = addBooks();
		await openList();
		expect(screen.queryByRole('button', { name: /^Mark all/ }), 'without a search').toBeNull();
		await openList('/transactions?q=status:!');
		expect(screen.getByRole('button', { name: 'Mark all 3 as reviewed' })).toBeVisible();
		await openList('/transactions?q=whole');

		await press('Mark all 2 as reviewed');
		await toReview(1);

		const marks = [wholeFoods, market, hardware].map((id) => transactions.get(id).review);
		expect(marks).toEqual(['reviewed', 'reviewed', 'to_review']);
		expect(backend.saved).toHaveLength(1);
		expect(screen.queryByRole('button', { name: /^Mark all/ }), 'nothing is left').toBeNull();
	});

	it('also marks those that a search finds but has not loaded yet', async () => {
		const { wholeFoods } = addBooks();
		const kiosks = Array.from({ length: 103 }, (_, index) =>
			transactions.add(
				`2026-12-15 ${index < 2 ? '*' : '!'} Kiosk\n    Expenses:Household  ${index + 1}.00 USD\n    Assets:Ally Bank:Checking`
			)
		);
		await openList('/transactions?q=kiosk');

		await press('Mark all 101 as reviewed');
		await toReview(3);

		expect(kiosks.every((id) => transactions.get(id).review === 'reviewed')).toBe(true);
		expect(transactions.get(wholeFoods).review).toBe('to_review');
		expect(backend.saved.map(({ body }) => body)).toEqual([{ q: 'kiosk', count: 101 }]);
	});

	it('marks none when there are others by now than what was shown', async () => {
		addBooks();
		await openList('/transactions?q=status:!');
		transactions.add(
			'2026-12-23 ! Unseen\n    Expenses:Household  7.00 USD\n    Assets:Ally Bank:Checking'
		);

		await press('Mark all 3 as reviewed');

		await findAlert(COUNT_IS_OFF);
		await settle();
		expect(backend.saved).toEqual([]);
		for (const who of [WHOLE_FOODS, MARKET, HARDWARE]) expect(words(who)).toContain('To review');
	});
});

describe('a change that was saved, when the page cannot refresh', () => {
	it.each([
		{
			what: 'a category',
			path: '/transactions',
			act: () => choose(picker(WHOLE_FOODS), 'Household'),
			isShown: () => picker(WHOLE_FOODS).selectedOptions[0]!.text.trim() === 'Household'
		},
		{
			what: 'marking all',
			path: '/transactions?q=status:!',
			act: () => press('Mark all 3 as reviewed'),
			isShown: () => listed().every((who) => !words(who).includes('To review'))
		}
	])('does not look like a failure: $what', async ({ path, act, isShown }) => {
		addBooks();
		await openList(path);
		backend.offlineAfterSave = true;
		await act();
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();

		expect(screen.queryByRole('alert')).toBeNull();
		expect(isShown() || /couldn't refresh/i.test(statusText())).toBe(true);
	});
});
