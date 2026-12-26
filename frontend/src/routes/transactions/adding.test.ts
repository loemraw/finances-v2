import { fireEvent, screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	field,
	findAlert,
	optionsOf,
	press,
	settle,
	transactions
} from '../accounts/testing/harness';
import { addBooks, backInList, expectMoney, fill, openAdding, words } from './testing/helpers';

const CHECKING = 'Assets:Ally Bank:Checking';
const SAVINGS = 'Assets:Ally Bank:Savings';

const LUNCH = {
	Date: '2026-12-21',
	Payee: 'Lunch place',
	Amount: '-12.50',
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
			what: 'spending',
			values: LUNCH,
			added: { [CHECKING]: '-12.5', 'Expenses:Food:Groceries': '12.5' },
			shown: '−12.50'
		},
		{
			what: 'a refund, which is money coming in',
			values: { ...LUNCH, Amount: '12.50' },
			added: { [CHECKING]: '12.5', 'Expenses:Food:Groceries': '-12.5' },
			shown: '12.50'
		},
		{
			what: 'income',
			values: { ...LUNCH, Amount: '2,400', 'Category or account': 'Salary' },
			added: { [CHECKING]: '2400', 'Income:Salary': '-2400' },
			shown: '2,400.00'
		},
		{
			what: 'a move to another account',
			values: { ...LUNCH, Amount: '500', 'Category or account': 'Savings' },
			added: { [CHECKING]: '-500', [SAVINGS]: '500' },
			shown: '500.00'
		}
	])('takes the sign as it is typed: $what', async ({ values, added, shown }) => {
		addBooks();
		transactions.add(`2026-12-02 * Acme\n    ${CHECKING}  100.00 USD\n    Income:Salary`);
		await openAdding({});
		// In New York it is still the 24th.
		expect(['', '2026-12-24']).toContain(field('Date').value);
		expect(optionsOf(field('Category or account'))).toEqual(
			expect.arrayContaining(['Food: Groceries', 'Salary', 'Savings'])
		);
		await fill(values);

		await press('Add');
		await backInList();

		expect(transactions.all).toHaveLength(6);
		expect(transactions.all.at(-1)).toMatchObject({
			date: '2026-12-21',
			payee: 'Lunch place',
			note: 'with Sam',
			review: 'reviewed'
		});
		expect(parts()).toEqual(added);
		expectMoney(words('Lunch place, Dec 21'), shown);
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
