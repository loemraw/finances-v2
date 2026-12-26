import { screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	choose,
	findAlert,
	open,
	press,
	settle,
	statusText,
	submitOf,
	textOf,
	transactions,
	type
} from '../accounts/testing/harness';
import {
	addBooks,
	askToDelete,
	click,
	fillInCategory,
	HARDWARE,
	listed,
	markIn,
	openList,
	openText,
	picker,
	RENT,
	search,
	WHOLE_FOODS,
	words,
	wordsAt
} from './testing/helpers';

const pickHousehold = () => choose(picker(WHOLE_FOODS), 'Household');
const mark = () => click(markIn(WHOLE_FOODS));

const alerts = () => screen.queryAllByRole('alert').map(textOf);

describe('a change that was saved', () => {
	const SAVES = [
		{ what: 'a category', act: pickHousehold, says: 'Whole Foods is now in Household' },
		{
			what: 'a category with a longer name',
			act: () => choose(picker(HARDWARE), 'Food: Groceries'),
			says: 'Corner Hardware is now in Food: Groceries'
		},
		{
			what: 'a new category',
			act: async () => {
				await choose(picker(WHOLE_FOODS), 'Something new…');
				await click(submitOf(await fillInCategory('Snacks', 'Money out')));
			},
			says: 'Whole Foods is now in Snacks'
		},
		{ what: 'a mark', act: mark, says: 'Whole Foods is reviewed' },
		{
			what: 'deleting',
			act: async () => {
				await openText(WHOLE_FOODS, transactions.all[1]!.id);
				await askToDelete();
				await press('Delete');
			},
			says: 'Deleted Whole Foods, Dec 1'
		}
	];

	it.each(
		// In the second one, the row is gone afterwards.
		SAVES.flatMap((save) =>
			['/transactions', '/transactions?q=status:!'].map((path) => ({ ...save, path }))
		)
	)('says so: $what, at $path', async ({ act, says, path }) => {
		addBooks();
		await openList(path);
		expect(statusText()).not.toContain(says);
		await act();

		await waitFor(() => expect(statusText()).toContain(says));
		await settle();
		expect(statusText()).toContain(says);
		expect(alerts()).toEqual([]);
	});

	it('takes away the error of the one before, however it is saved', async () => {
		const { wholeFoods: id } = addBooks();
		await openList();
		for (const again of [
			pickHousehold,
			async () => {
				const input = await openText(WHOLE_FOODS, id);
				await type(input, input.value.replace('84.20', '48.20'));
				await press('Save');
			}
		]) {
			const { length } = backend.saved;
			backend.failNext('PATCH', /./, 'The disk is full');
			await choose(picker(WHOLE_FOODS), 'Rent');
			await findAlert('The disk is full');
			await settle();

			await again();
			await waitFor(() => expect(backend.saved).toHaveLength(length + 1));
			await waitFor(() => expect(alerts()).toEqual([]));
		}
	});
});

describe('a change without an answer', () => {
	const NO_ANSWER = "Couldn't reach the app";

	it.each([
		{
			what: 'a category',
			act: () => choose(picker(HARDWARE), 'Food: Groceries'),
			says: 'This may not have been changed to "Food: Groceries".'
		},
		{ what: 'a mark', act: () => click(markIn(HARDWARE)), says: 'This may not have been' }
	])('says at the row that it may not be saved, and why: $what', async ({ act, says }) => {
		addBooks();
		await openList();
		const release = backend.hold('PATCH', /./);
		await act();
		await waitFor(() => expect(backend.sent).toHaveLength(1));
		backend.offline = true;
		release();

		await findAlert(says);
		backend.offline = false;
		await settle();
		const [said, ...others] = alerts();
		expect(others).toEqual([]);
		expect(said).toContain(NO_ANSWER);
		expect(said!.indexOf(says)).toBeLessThan(said!.indexOf(NO_ANSWER));
		expect(wordsAt(HARDWARE)).toContain(says);
	});

	it.each(['another search', 'another page'])('names the transaction after %s', async (where) => {
		addBooks();
		await open('/transactions', true);
		await screen.findByRole('table', { name: 'Transactions' });
		const release = backend.hold('PATCH', /./);
		await choose(picker(HARDWARE), 'Food: Groceries');
		await waitFor(() => expect(backend.sent).toHaveLength(1));
		if (where === 'another page') await open('/accounts', true);
		else {
			await search('rent');
			await waitFor(() => expect(listed()).toEqual([RENT]));
		}
		await settle();
		backend.offline = true;
		release();
		await settle();
		backend.offline = false;

		if (alerts().length === 0) await open('/transactions?q=rent', true);
		await findAlert('Corner Hardware, Dec 10 may not have been changed to "Food: Groceries".');
		await findAlert(NO_ANSWER);
	});
});

describe('while a row is saving', () => {
	it.each([
		{ what: 'a category', act: pickHousehold },
		{ what: 'a mark', act: mark }
	])('it says so instead of "To review", and others can be used: $what', async ({ act }) => {
		addBooks();
		await openList();
		const release = backend.hold('PATCH', /./);
		backend.failNext('PATCH', /./, 'The disk is full');
		await act();
		await waitFor(() => expect(backend.sent).toHaveLength(1));

		await waitFor(() => expect(words(WHOLE_FOODS)).toContain('Saving…'));
		expect(words(WHOLE_FOODS)).not.toContain('To review');
		expect(markIn(WHOLE_FOODS)).toBeDisabled();
		expect(words(HARDWARE)).toContain('To review');
		expect(words(HARDWARE)).not.toContain('Saving…');
		expect(markIn(HARDWARE)).toBeEnabled();
		expect(picker(HARDWARE)).toBeEnabled();

		release();
		await findAlert('The disk is full');
		await waitFor(() => expect(words(WHOLE_FOODS)).toContain('To review'));
		expect(words(WHOLE_FOODS)).not.toContain('Saving…');
		expect(markIn(WHOLE_FOODS)).toBeEnabled();
	});
});

describe('what is left to review', () => {
	const NOTHING_LEFT = 'Nothing left to review';

	it('is one, and then nothing', async () => {
		const { hardware } = addBooks();
		await openList('/transactions?q=hardware');
		expect(screen.queryByRole('button', { name: /^Mark all/ })).toBeNull();
		await press('Mark 1 as reviewed');

		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();
		expect(transactions.get(hardware).review).toBe('reviewed');
		expect(listed(), 'the search still finds it').toEqual([HARDWARE]);
		expect(screen.queryByText(NOTHING_LEFT)).toBeNull();
	});

	it.each([
		{ how: 'all at once', act: () => press('Mark all 3 as reviewed') },
		{
			how: 'one by one',
			act: async () => {
				for (const left of [2, 1, 0]) {
					await click(markIn(listed()[0]!));
					await waitFor(() => expect(listed()).toHaveLength(left));
				}
			}
		}
	])('is nothing in "To review" after the last one: $how', async ({ act }) => {
		addBooks();
		await openList('/transactions?q=status:!');
		await act();

		await screen.findByText(NOTHING_LEFT);
		await settle();
		expect(screen.queryByText('Nothing found')).toBeNull();
		await open('/transactions?q=status:!');
		await screen.findByText(NOTHING_LEFT);
		expect(screen.queryByText('Nothing found')).toBeNull();
	});
});
