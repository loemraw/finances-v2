import { expect, it } from 'vitest';
import { placeName } from '../routes/budgets/data';
import { nameOf } from '../routes/transactions/data';

it.each([
	['Expenses:Unknown', 'Unknown spending'],
	['Income:Unknown', 'Unknown income'],
	['Expenses:Unknown:Cash', 'Unknown: Cash'],
	['Expenses:Food:Groceries', 'Food: Groceries']
])('calls %s "%s", on Budgets as on Transactions', (id, name) => {
	expect(placeName(id, [])).toBe(name);
	expect(nameOf(id, { accounts: new Map(), categories: [] })).toBe(name);
});
