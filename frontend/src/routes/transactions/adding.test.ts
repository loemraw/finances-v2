import { fireEvent, screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	field,
	findAlert,
	noField,
	optionsOf,
	pick,
	press,
	settle,
	transactions
} from '../accounts/testing/harness';
import {
	addBooks,
	backInList,
	chooseIn,
	expectMoney,
	fill,
	listed,
	openAdding,
	openList,
	words
} from './testing/helpers';

const CHECKING = 'Assets:Ally Bank:Checking';
const SAVINGS = 'Assets:Ally Bank:Savings';
const CHASE = 'Assets:Chase:Checking';

const LUNCH = {
	Date: '2026-12-21',
	Payee: 'Lunch place',
	Amount: '12.50',
	Account: 'Checking',
	'Category or account': 'Food: Groceries',
	'Note (optional)': 'with Sam'
};

/** What each part of the newest transaction in the books adds to its account. */
const parts = () =>
	Object.fromEntries(
		transactions.all.at(-1)!.postings.map(({ account, amount }) => [account, amount.quantity])
	);

const submit = () => screen.getByRole<HTMLButtonElement>('button', { name: 'Add' });

describe('adding a transaction', () => {
	it.each([
		{
			what: 'a plain amount for a category under "Money out"',
			values: LUNCH,
			added: { [CHECKING]: '-12.5', 'Expenses:Food:Groceries': '12.5' },
			shown: '−12.50'
		},
		{
			what: 'the same with a minus sign',
			values: { ...LUNCH, Amount: '-12.50' },
			added: { [CHECKING]: '-12.5', 'Expenses:Food:Groceries': '12.5' },
			shown: '−12.50'
		},
		{
			what: 'a refund, with a plus sign',
			values: { ...LUNCH, Amount: '+12.50' },
			added: { [CHECKING]: '12.5', 'Expenses:Food:Groceries': '-12.5' },
			shown: '12.50'
		},
		{
			what: 'a plain amount for a category under "Money in"',
			values: { ...LUNCH, Amount: '2,400', 'Category or account': 'Salary' },
			added: { [CHECKING]: '2400', 'Income:Salary': '-2400' },
			shown: '2,400.00'
		},
		{
			what: 'pay that is taken back, with a real minus sign',
			values: { ...LUNCH, Amount: '\u2212100', 'Category or account': 'Salary' },
			added: { [CHECKING]: '-100', 'Income:Salary': '100' },
			shown: '−100.00'
		},
		{
			what: 'a move to another account',
			values: { ...LUNCH, Amount: '500', 'Category or account': 'Savings' },
			added: { [CHECKING]: '-500', [SAVINGS]: '500' },
			shown: '500.00'
		}
	])('knows which way the money goes: $what', async ({ values, added, shown }) => {
		addBooks();
		transactions.declare('Income:Salary');
		await openAdding({});
		// In New York it is still the 24th.
		expect(['', '2026-12-24']).toContain(field('Date').value);
		for (const label of ['Account', 'Category or account']) {
			expect(field(label)).toHaveDisplayValue('Choose…');
		}
		expect(field('Amount'), 'says how to enter a refund').toHaveAccessibleDescription(/\+|plus/i);
		await fill(values);

		await press('Add');
		await backInList();

		expect(transactions.all).toHaveLength(5);
		expect(transactions.all.at(-1)).toMatchObject({
			date: '2026-12-21',
			payee: 'Lunch place',
			note: 'with Sam',
			review: 'reviewed'
		});
		expect(parts()).toEqual(added);
		expectMoney(words('Lunch place, Dec 21'), shown);
	});

	it.each([
		{ group: 'Money out', added: { [CHASE]: '-25', 'Expenses:Gifts': '25' } },
		{ group: 'Money in', added: { [CHASE]: '25', 'Income:Gifts': '-25' } }
	] as const)('tells names apart that are used twice, for $group', async ({ group, added }) => {
		addBooks();
		backend.addAccount({ name: 'Checking', bank: 'Chase' });
		transactions.declare('Expenses:Gifts', 'Income:Gifts');
		await openAdding({});
		const checking = (picker: HTMLElement) =>
			optionsOf(picker).filter((option) => option.includes('Checking'));
		for (const label of ['Account', 'Category or account']) {
			const banks = checking(field(label)).map((option) => /Ally Bank|Chase/.exec(option)?.[0]);
			expect(banks.sort(), label).toEqual(['Ally Bank', 'Chase']);
		}

		const atChase = checking(field('Account')).find((option) => option.includes('Chase'))!;
		await fill({ Date: '2026-12-21', Payee: 'Sam', Amount: '25', Account: atChase });
		await chooseIn(field('Category or account'), group, 'Gifts');
		await press('Add');
		await waitFor(() => expect(transactions.all).toHaveLength(5));

		expect(parts()).toEqual(added);
	});

	it('adds nothing when cancelled', async () => {
		addBooks();
		await openAdding(LUNCH);
		await pick('Cancel');
		await backInList();

		expect(listed()).toHaveLength(4);
		expect(backend.sent).toEqual([]);
	});

	it('says that it needs a main asset when there is none', async () => {
		addBooks();
		backend.main = null;
		await openList();
		await pick('Add transaction');
		if (!noField('Payee')) {
			await fill(LUNCH);
			await press('Add');
			await settle();
			expect(field('Payee')).toHaveValue('Lunch place');
		}

		await waitFor(() => expect(document.body).toHaveTextContent(/main asset/i));
		expect(transactions.all).toHaveLength(4);
	});

	it('keeps what was typed when it fails, and adds one however often the button is pressed', async () => {
		addBooks();
		await openAdding(LUNCH);
		backend.failNext('POST', /transactions$/, 'The disk is full');
		await press('Add');

		await findAlert('The disk is full');
		for (const [label, value] of Object.entries(LUNCH)) {
			expect(field(label)).toHaveDisplayValue(value);
		}
		expect(transactions.all).toHaveLength(4);

		const release = backend.hold('POST', /transactions$/);
		await waitFor(() => expect(submit()).toBeEnabled());
		await fireEvent.click(submit());
		await settle();
		await fireEvent.click(submit());
		release();
		await backInList();
		expect(transactions.all).toHaveLength(5);
	});

	it.each([
		{ what: 'an amount that is no number', wrong: 'Amount', value: '12,5' },
		{ what: 'no account', wrong: 'Account', value: null },
		{ what: 'no category', wrong: 'Category or account', value: null },
		{ what: 'a negative move', wrong: 'Amount', value: '-500' }
	])('points out $what, and adds nothing', async ({ what, wrong, value }) => {
		addBooks();
		const values: Record<string, string> = { ...LUNCH };
		if (what === 'a negative move') values['Category or account'] = 'Savings';
		if (value === null) delete values[wrong];
		else values[wrong] = value;
		await openAdding(values);

		await press('Add');
		await settle();

		// The page may know the rule itself, or show the reason of the backend.
		const isMarked = field(wrong).getAttribute('aria-invalid') === 'true';
		expect(isMarked || screen.queryByRole('alert') !== null).toBe(true);
		expect(transactions.all).toHaveLength(4);
		expect(field('Payee')).toHaveValue('Lunch place');
	});
});
