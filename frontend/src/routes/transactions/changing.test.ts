import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	choose,
	field,
	findAlert,
	noField,
	offersOlder,
	open,
	optionsOf,
	press,
	settle,
	statusText,
	submitOf,
	textOf,
	transactions,
	type
} from '../accounts/testing/harness';
import { LIST_CHANGED } from './testing/fake-transactions';
import {
	addBooks,
	chooseIn,
	askToDelete,
	expectCategory,
	expectMoney,
	fillInCategory,
	groupsOf,
	HARDWARE,
	listed,
	MARKET,
	markIn,
	openList,
	openText,
	picker,
	RENT,
	row,
	search,
	searched,
	WHOLE_FOODS,
	words,
	wordsAt
} from './testing/helpers';

const GROCERIES = { account: 'Expenses:Food:Groceries', name: 'Food: Groceries' };
const HOUSEHOLD = { account: 'Expenses:Household', name: 'Household' };

/** What a row says when it was changed elsewhere before someone changed it. */
const NOT_SAVED =
	"This changed since you opened it, so your change wasn't saved. Check it and try again.";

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
		{ ...PICK, why: 'it changed elsewhere meanwhile', reason: NOT_SAVED },
		{ ...MARK, why: 'saving fails', reason: 'The disk is full' }
	])('does not look saved: $what, when $why', async ({ act, reason }) => {
		const { wholeFoods } = addBooks();
		await openList();
		const release = backend.hold('PATCH', /./);
		await act();
		await waitFor(() => expect(backend.sent).toHaveLength(1));

		if (reason === 'The disk is full') backend.failNext('PATCH', /./, reason);
		else if (reason === NOT_SAVED) {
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

describe('a row that is not what is in the books any more', () => {
	const PICK = { what: 'a category', act: () => choose(picker(WHOLE_FOODS), 'Household') };
	const MARK = { what: 'a mark', act: () => fireEvent.click(markIn(WHOLE_FOODS)) };

	it.each([PICK, MARK])('approves nothing that was not seen: $what', async ({ act }) => {
		const { wholeFoods } = addBooks();
		await openList();
		const seen = transactions.textOf(wholeFoods);
		transactions.edit(wholeFoods, seen.replace('84.20', '94.20'));
		await act();

		await findAlert(NOT_SAVED);
		await waitFor(() => expectMoney(words(WHOLE_FOODS), '−94.20'));
		await settle();
		expect(wordsAt(WHOLE_FOODS)).toContain(NOT_SAVED);
		expect(wordsAt(MARKET)).not.toContain(NOT_SAVED);
		expect(words(WHOLE_FOODS)).not.toContain('84.20');
		expect(backend.sent.map(({ body }) => body.expected)).toEqual([seen]);
		expect(backend.saved).toEqual([]);
		await expectCategory({ who: WHOLE_FOODS, id: wholeFoods }, { ...GROCERIES, toReview: true });

		// Having seen it, someone can go ahead.
		await act();
		await toReview(2);
		await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
		expect(transactions.get(wholeFoods).review).toBe('reviewed');
		expect(transactions.textOf(wholeFoods)).toContain('94.20');
	});

	it('gets no new category either', async () => {
		const { wholeFoods } = addBooks();
		await openList();
		await choose(picker(WHOLE_FOODS), 'Something new…');
		const form = await fillInCategory('Snacks', 'Money out');
		const changed = transactions.textOf(wholeFoods).replace('84.20', '94.20');
		transactions.edit(wholeFoods, changed);
		await fireEvent.click(submitOf(form));

		await findAlert(NOT_SAVED);
		await waitFor(() => expectMoney(words(WHOLE_FOODS), '−94.20'));
		expect(backend.saved).toEqual([]);
		expect(transactions.textOf(wholeFoods)).toBe(changed);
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
		const version = transactions.versionOf('kiosk');

		await press('Mark all 101 as reviewed');
		await toReview(3);

		expect(kiosks.every((id) => transactions.get(id).review === 'reviewed')).toBe(true);
		expect(transactions.get(wholeFoods).review).toBe('to_review');
		expect(backend.saved.map(({ body }) => body)).toEqual([{ q: 'kiosk', version }]);
	});

	const UNSEEN =
		'2026-12-23 ! Unseen\n    Expenses:Household  7.00 USD\n    Assets:Ally Bank:Checking';

	it.each([
		{
			what: 'another one came',
			change: () => void transactions.add(UNSEEN),
			count: 4,
			isShown: () => listed().includes('Unseen, Dec 23')
		},
		{
			what: 'another one took the place of one',
			change: ({ hardware }: ReturnType<typeof addBooks>) => {
				transactions.edit(hardware, transactions.textOf(hardware).replace(' ! ', ' * '));
				transactions.add(UNSEEN);
			},
			count: 3,
			isShown: () => listed().includes('Unseen, Dec 23') && !listed().includes(HARDWARE)
		},
		{
			what: 'one has another amount',
			change: ({ wholeFoods }: ReturnType<typeof addBooks>) =>
				transactions.edit(wholeFoods, transactions.textOf(wholeFoods).replace('84.20', '94.20')),
			count: 3,
			isShown: () => words(WHOLE_FOODS).includes('94.20')
		}
	])('marks none when $what meanwhile, and shows it', async ({ change, count, isShown }) => {
		const books = addBooks();
		await openList('/transactions?q=status:!');
		change(books);
		const before = transactions.all;

		await press('Mark all 3 as reviewed');

		await findAlert(LIST_CHANGED);
		await waitFor(() => expect(isShown()).toBe(true));
		expect(backend.saved).toEqual([]);
		expect(transactions.all).toEqual(before);

		// Having seen what there is now, someone can go ahead.
		await press(`Mark all ${count} as reviewed`);
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
		expect(transactions.all.every(({ review }) => review === 'reviewed')).toBe(true);
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('marks the rest after one of them was changed in its row', async () => {
		addBooks();
		await openList('/transactions?q=status:!');
		await choose(picker(WHOLE_FOODS), 'Household');
		await press('Mark all 2 as reviewed');

		await waitFor(() => expect(backend.saved).toHaveLength(2));
		await settle();
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('marks nothing unseen after older ones were added to the list', async () => {
		addBooks();
		const kiosk = (number: number) =>
			`2026-12-15 ! Kiosk\n    Expenses:Household  ${number}.00 USD\n    Assets:Ally Bank:Checking`;
		const ids = Array.from({ length: 101 }, (_, index) => transactions.add(kiosk(index + 1)));
		await openList('/transactions?q=kiosk');
		transactions.edit(ids[100]!, kiosk(5555)); // the first one in the list
		await press('Show older');
		await waitFor(() => expect(offersOlder()).toBe(false));
		await settle();

		const isSeen = /5,?555\.00/.test(textOf(document.body));
		await press('Mark all 101 as reviewed');
		await settle();
		if (!isSeen) expect(backend.saved).toEqual([]);
		await waitFor(() => expect(textOf(document.body)).toMatch(/5,?555\.00/));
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

describe('marking all when the answer gets lost', () => {
	const CLAIM = /nothing (was|has been|is) (marked|saved)|(not|n't) (been )?(marked|saved)/i;

	async function markAndLoseTheAnswer(): Promise<void> {
		addBooks();
		await openList('/transactions?q=status:!');
		backend.losesAnswer = true;
		await press('Mark all 3 as reviewed');
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
	}

	it('shows them as reviewed when the page can refresh', async () => {
		await markAndLoseTheAnswer();

		await waitFor(() => expect(listed()).toEqual([]));
		expect(textOf(document.body)).not.toMatch(CLAIM);
	});

	it('does not claim that nothing was marked when the page cannot refresh', async () => {
		backend.offlineAfterSave = true;
		await markAndLoseTheAnswer();

		expect(textOf(document.body)).toMatch(/couldn't (reach|refresh)/i);
		expect(textOf(document.body)).not.toMatch(CLAIM);

		backend.offline = backend.offlineAfterSave = false;
		await press('Try again');
		await waitFor(() => expect(listed()).toEqual([]));
		expect(textOf(document.body)).not.toMatch(CLAIM);
		expect(backend.sent).toHaveLength(1);
	});
});

describe('a change that fails after someone moved on', () => {
	const REASON = 'The disk is full';
	interface Change {
		what: string;
		method: string;
		/** How it is named when it wasn't saved. */
		named: RegExp;
		start: (id: string) => Promise<unknown>;
	}
	const CATEGORY: Change = {
		what: 'a category',
		method: 'PATCH',
		named: /Whole Foods/,
		start: () => choose(picker(WHOLE_FOODS), 'Household')
	};
	const CHANGES: Change[] = [
		CATEGORY,
		{
			what: 'a mark',
			method: 'PATCH',
			named: /Whole Foods/,
			start: () => fireEvent.click(markIn(WHOLE_FOODS))
		},
		{
			what: 'a new category',
			method: 'PATCH',
			named: /Whole Foods/,
			start: async () => {
				await choose(picker(WHOLE_FOODS), 'Something new…');
				await fireEvent.click(submitOf(await fillInCategory('Snacks', 'Money out')));
			}
		},
		{
			what: 'a text',
			method: 'PUT',
			named: /Whole Foods/,
			start: async (id) => {
				const input = await openText(WHOLE_FOODS, id);
				await type(input, input.value.replace('84.20', '94.20'));
				await press('Save');
			}
		},
		{
			what: 'deleting',
			method: 'DELETE',
			named: /Whole Foods/,
			start: async (id) => {
				await openText(WHOLE_FOODS, id);
				await askToDelete();
				await press('Delete');
			}
		},
		{
			what: 'marking all',
			method: 'POST',
			named: /review/i,
			start: () => press('Mark all 2 as reviewed')
		}
	];

	/** Starts a change, which waits for its answer until the returned function is called. */
	async function start({ method, start }: Change): Promise<{ id: string; release: () => void }> {
		const { wholeFoods: id } = addBooks();
		await open('/transactions?q=whole', true);
		await screen.findByRole('table', { name: 'Transactions' });
		const release = backend.hold(method, /./);
		await start(id);
		await waitFor(() => expect(backend.sent).toHaveLength(1));
		return { id, release };
	}

	const alerts = () => screen.queryAllByRole('alert').map(textOf);

	function expectSaid(named: RegExp, reason: string): void {
		const said = alerts().filter((alert) => alert.includes(reason));
		expect(said, alerts().join()).toHaveLength(1);
		expect(said[0]!.replace(reason, '')).toMatch(named);
	}

	it.each(CHANGES)('is said in the list of another search: $what', async (change) => {
		const { release } = await start(change);
		await search('rent');
		await waitFor(() => expect(listed()).toEqual([RENT]));
		expect(alerts()).toEqual([]);
		backend.failNext(change.method, /./, REASON);
		release();

		await waitFor(() => expectSaid(change.named, REASON));
		await settle();
		expectSaid(change.named, REASON);
		expect(listed()).toEqual([RENT]);
		expect(searched()).toBe('rent');
		expect(backend.saved).toEqual([]);
	});

	it('is said when it changed elsewhere, too', async () => {
		const { id, release } = await start(CATEGORY);
		await search('rent');
		await waitFor(() => expect(listed()).toEqual([RENT]));
		transactions.edit(id, transactions.textOf(id).replace('84.20', '94.20'));
		release();

		await waitFor(() => expectSaid(CATEGORY.named, 'changed'));
		expect(backend.saved).toEqual([]);
	});

	it.each(CHANGES)('is said on another page, or on the way back: $what', async (change) => {
		const { release } = await start(change);
		await open('/accounts', true);
		backend.failNext(change.method, /./, REASON);
		release();
		await settle();

		if (alerts().length === 0) {
			await open('/transactions?q=rent', true);
			await waitFor(() => expect(listed()).toEqual([RENT]));
		}
		await waitFor(() => expectSaid(change.named, REASON));
		expect(backend.saved).toEqual([]);
	});
});
