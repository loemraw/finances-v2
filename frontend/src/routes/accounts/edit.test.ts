import { fireEvent, screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	budget,
	canLeaveByCancel,
	choose,
	destinations,
	expectFieldError,
	expectLeadsTo,
	expectOthers,
	field,
	findAlert,
	findField,
	hrefOf,
	linkAbove,
	linksAbove,
	noField,
	open,
	optionsOf,
	pathTo,
	press,
	settle,
	type
} from './testing/harness';
import type { StoredAccount } from './testing/fake-backend';

const EVERYDAY_HINT = "Money moving between everyday accounts doesn't count in your budget.";

async function openEditOf(account: StoredAccount): Promise<void> {
	await open(pathTo(account, '/edit'));
	await waitFor(async () => expect(await findField('Name')).toHaveValue(account.name));
}

async function openEdit() {
	backend.addDollar();
	const account = backend.addAccount({ name: 'Everyday', bank: 'Mercury', last4: '4821' });
	await openEditOf(account);
	return account;
}

describe('editing an account', () => {
	it('saves the changes, including what was cleared, and returns to the account', async () => {
		const account = await openEdit();
		expect(screen.getByRole('heading', { level: 1, name: 'Edit account' })).toBeVisible();
		await waitFor(() => optionsOf(field('Bank (optional)')));
		expect(field('Bank (optional)')).toHaveDisplayValue('Mercury');
		expect(field('Last 4 digits (optional)')).toHaveValue('4821');
		expect(noField(/notes/i)).toBe(true);
		expectLeadsTo(screen.getByRole('link', { name: 'Cancel' }), pathTo(account));

		await type(field('Name'), 'Checking');
		await choose(field('Bank (optional)'), 'No bank');
		await type(field('Last 4 digits (optional)'), '');
		await press('Save changes');

		// Its address follows its name and bank.
		await waitFor(() => expect(destinations).toEqual([pathTo('Assets:Checking')]));
		expect(account).toMatchObject({
			name: 'Checking',
			bank: null,
			last4: null,
			kind: 'checking',
			everyday: true,
			closed: null
		});
		expect(backend.sent).toHaveLength(1);
	});

	it('changes whether it is an everyday account, and says what that means', async () => {
		const account = await openEdit();
		const everyday = screen.getByRole('checkbox', { name: 'Everyday account' });
		expect(everyday).toBeChecked();
		expect(everyday).toHaveAccessibleDescription(expect.stringContaining(EVERYDAY_HINT));

		await fireEvent.click(everyday);
		await press('Save changes');

		await waitFor(() => expect(destinations).toEqual([pathTo(account)]));
		expect(account).toMatchObject({ everyday: false, name: 'Everyday', bank: 'Mercury' });
	});

	it('starts from the setting of the account, whatever its kind, and keeps it', async () => {
		backend.addDollar();
		const account = backend.addAccount({ name: 'Brokerage', kind: 'investments' });
		await openEditOf(account);
		expect(screen.getByRole('checkbox', { name: 'Everyday account' })).not.toBeChecked();
		expect(noField('What is it?'), 'what it is stays').toBe(true);

		await type(field('Last 4 digits (optional)'), '1102');
		await press('Save changes');

		await waitFor(() => expect(destinations).toEqual([pathTo(account)]));
		expect(account).toMatchObject({ last4: '1102', everyday: false, kind: 'investments' });
	});

	it('changes only what was touched, and leaves what was changed elsewhere', async () => {
		const account = await openEdit();
		account.last4 = '1102';
		account.everyday = false;
		await type(field('Name'), 'Checking');
		await press('Save changes');

		await waitFor(() => expect(destinations).toEqual([pathTo('Assets:Mercury:Checking')]));
		expect(backend.sent.map((write) => write.body)).toEqual([{ name: 'Checking' }]);
		expect(account).toMatchObject({ last4: '1102', everyday: false });
	});

	it('links back to the account, by its name', async () => {
		const account = await openEdit();

		for (const link of [linkAbove('Everyday'), screen.getByRole('link', { name: 'Cancel' })]) {
			expectLeadsTo(link, pathTo(account));
		}
		expect(screen.queryByRole('link', { name: 'All accounts' })).toBeNull();
	});

	it('links back to the account when it could not be loaded', async () => {
		backend.addDollar();
		const account = backend.addAccount({ name: 'Everyday' });
		backend.offline = true;
		await open(pathTo(account, '/edit'));

		await screen.findByRole('button', { name: 'Try again' });
		expectLeadsTo(linkAbove('Account'), pathTo(account));
		expect(screen.queryByRole('link', { name: 'All accounts' })).toBeNull();

		backend.offline = false;
		await press('Try again');
		await waitFor(() => expectLeadsTo(linkAbove('Everyday'), pathTo(account)));
	});

	it('only links to the list when the account does not exist', async () => {
		backend.addDollar();
		await open(pathTo('Assets:Nowhere', '/edit'));

		await screen.findByRole('heading', { level: 1, name: 'Account not found' });
		await settle();
		expect(linksAbove()).toEqual([]);
		expect(screen.getAllByRole('link').map(hrefOf)).toEqual(['/accounts']);
	});

	/** The edit page of an account at `bank`, when Ally and Chase have been used too. */
	async function openAt(bank: string | null) {
		backend.addDollar();
		backend.addAccount({ name: 'Visa', bank: 'Chase' });
		backend.addAccount({ name: 'Savings', bank: 'Ally' });
		const account = backend.addAccount({ name: 'Everyday', bank });
		await openEditOf(account);
		await waitFor(() => optionsOf(field('Bank (optional)')));
		return { account, select: field('Bank (optional)') };
	}

	it.each([
		['Mercury', ['No bank', 'Ally', 'Chase', 'Mercury', 'Another bank…'], 'Mercury'],
		[null, ['No bank', 'Ally', 'Chase', 'Another bank…'], 'No bank']
	])('starts on the bank of the account, and keeps it: %s', async (bank, options, shown) => {
		const { account, select } = await openAt(bank);
		expect(optionsOf(select)).toEqual(options);
		expect(select).toHaveDisplayValue(shown);
		expect(noField('Bank name')).toBe(true);

		await type(field('Name'), 'Checking');
		await press('Save changes');

		await waitFor(() => expect(account.name).toBe('Checking'));
		expect(account.bank).toBe(bank);
	});

	it('offers a bank that only an archived account uses', async () => {
		backend.addDollar();
		backend.addAccount({ name: 'Old savings', bank: 'Ally', closed: '2026-03-01' });
		await openEditOf(backend.addAccount({ name: 'Everyday' }));

		await waitFor(() => {
			expect(optionsOf(field('Bank (optional)'))).toEqual(['No bank', 'Ally', 'Another bank…']);
		});
	});

	it.each([
		['Ally', 'Ally', 'Assets:Ally:Everyday'],
		['No bank', null, 'Assets:Everyday']
	])('changes the bank to "%s", and opens it there', async (choice, saved, id) => {
		const { account, select } = await openAt('Mercury');
		await choose(select, choice);
		await press('Save changes');

		await waitFor(() => expect(destinations).toEqual([pathTo(id)]));
		expect(account.bank).toBe(saved);
	});

	it('changes the bank to another one, which needs a name', async () => {
		const { account, select } = await openAt('Mercury');
		await choose(select, 'Another bank…');
		await type(await findField('Bank name'), '');
		await press('Save changes');
		await expectFieldError('Bank name', "Enter the bank's name");
		await settle();
		expect(backend.sent).toEqual([]);

		await type(field('Bank name'), 'Wells Fargo');
		await press('Save changes');

		await waitFor(() => expect(destinations).toEqual([pathTo('Assets:Wells Fargo:Everyday')]));
		expect(account.bank).toBe('Wells Fargo');
	});

	it('has a plain field for the bank when none has been used', async () => {
		backend.addDollar();
		const account = backend.addAccount({ name: 'Everyday' });
		await openEditOf(account);
		await settle();

		await type(screen.getByRole('textbox', { name: 'Bank (optional)' }), 'Mercury');
		await press('Save changes');

		await waitFor(() => expect(account.bank).toBe('Mercury'));
	});

	it('needs a name', async () => {
		await openEdit();
		await type(field('Name'), '');
		await press('Save changes');

		await expectFieldError('Name', 'Enter a name');
		await settle();
		expect(backend.sent).toEqual([]);
	});

	it('keeps what was typed when the new name is taken', async () => {
		const { account } = await openAt('Ally');
		await type(field('Name'), 'Savings');
		await press('Save changes');

		await findAlert('There is already an account called Savings at Ally');
		expect(field('Name')).toHaveValue('Savings');
		expect(destinations).toEqual([]);
		expect(account.name).toBe('Everyday');
	});

	it('archives as of today without asking, and returns to the list', async () => {
		const account = await openEdit();
		await press('Archive account');

		await waitFor(() => expect(destinations).toEqual(['/accounts']));
		expect(account.closed, 'today in New York').toBe('2026-12-24');
	});

	it.each([
		['Save changes', 'Archive account'],
		['Archive account', 'Save changes']
	])('allows nothing else while "%s" is running', async (action, other) => {
		await openEdit();
		await type(field('Name'), 'Checking');
		const release = backend.hold('PATCH', /account/);
		backend.failNext('PATCH', /account/, 'The database is locked');
		const button = screen.getByRole('button', { name: action });

		await press(action);
		await settle();
		await expectOthers('disabled', button, [other]);
		expect(await canLeaveByCancel()).toBe(false);

		release();
		await findAlert('The database is locked');
		await expectOthers('enabled', button, [other]);
		expect(await canLeaveByCancel()).toBe(true);
	});

	it("shows the backend's reason when it refuses to archive", async () => {
		const account = await openEdit();
		backend.failNext('PATCH', /account/, "The books don't pass the check", 409);
		await press('Archive account');

		await findAlert("The books don't pass the check");
		expect(destinations).toEqual([]);
		expect(account.closed).toBeNull();
		expect(field('Name')).toHaveValue('Everyday');
	});
});

describe('where an account is shown in the budget', () => {
	const LABEL = 'Show in the budget under';
	const HOME = 'Expenses:Home:Mortgage';

	async function openLoan(budget_under: string | null) {
		backend.addDollar();
		// The category is only a level, and an account is none.
		budget.declare(`${HOME}:Interest`, 'Expenses:Groceries', 'Assets:Savings plan');
		const fields = { name: 'Mortgage', bank: 'Wells Fargo', kind: 'loan', budget_under } as const;
		const account = backend.addAccount(fields);
		await openEditOf(account);
		return account;
	}

	it('starts on its own line, and can be a category, also after saving it failed', async () => {
		const account = await openLoan(null);
		await waitFor(() => {
			const options = optionsOf(field(LABEL));
			expect(options[0]).toBe('Its own line');
			expect(options).toEqual(expect.arrayContaining(['Home: Mortgage', 'Groceries']));
			expect(options.join()).not.toContain('Savings plan');
		});
		expect(field(LABEL)).toHaveDisplayValue('Its own line');
		await choose(field(LABEL), 'Home: Mortgage');
		backend.failNext('PATCH', /./, 'The disk is full');
		await press('Save changes');
		await findAlert('The disk is full');
		expect(field(LABEL)).toHaveDisplayValue('Home: Mortgage');

		await press('Save changes');
		await waitFor(() => expect(destinations).toEqual([pathTo(account)]));
		expect(backend.saved.map(({ body }) => body)).toEqual([{ budget_under: HOME }]);
		expect(account.budget_under).toBe(HOME);
	});

	it('is refused for an account with a target of its own, and stays chosen', async () => {
		const account = await openLoan(null);
		budget.addTarget(account.id, '-650', '2026-12');
		await waitFor(() => expect(optionsOf(field(LABEL))).toContain('Home: Mortgage'));
		await choose(field(LABEL), 'Home: Mortgage');
		await press('Save changes');

		await findAlert('It has a target of its own');
		expect(field(LABEL)).toHaveDisplayValue('Home: Mortgage');
		expect(account.budget_under).toBeNull();
		expect(destinations).toEqual([]);
	});

	it('goes back to its own line, and otherwise stays as it was', async () => {
		const account = await openLoan(HOME);
		await waitFor(() => expect(field(LABEL)).toHaveDisplayValue('Home: Mortgage'));
		await type(field('Last 4 digits (optional)'), '1102');
		await press('Save changes');
		await waitFor(() => expect(account.last4).toBe('1102'));
		expect(account.budget_under).toBe(HOME);

		await open('/accounts');
		await openEditOf(account);
		await waitFor(() => expect(field(LABEL)).toHaveDisplayValue('Home: Mortgage'));
		await choose(field(LABEL), 'Its own line');
		await press('Save changes');
		await waitFor(() => expect(account.budget_under).toBeNull());
	});

	it('is nothing to choose without a main asset, and the rest still works', async () => {
		const account = backend.addAccount({ name: 'Mortgage', kind: 'loan' });
		await openEditOf(account);
		await settle();
		expect(noField(LABEL)).toBe(true);
		expect(screen.queryByRole('alert')).toBeNull();

		await type(field('Last 4 digits (optional)'), '1102');
		await press('Save changes');
		await waitFor(() => expect(account.last4).toBe('1102'));
	});

	it('is nothing to choose for an everyday account', async () => {
		budget.declare(HOME);
		await openEdit();
		await settle();
		expect(noField(LABEL)).toBe(true);
	});
});
