import { screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	canLeaveByCancel,
	choose,
	destinations,
	expectFieldError,
	expectOthers,
	field,
	findAlert,
	findField,
	linkAbove,
	linksAbove,
	noField,
	open,
	optionsOf,
	press,
	settle,
	type
} from './testing/harness';

async function openEdit(hasAllocationRules = false) {
	backend.addDollar();
	const account = backend.addAccount({
		name: 'Everyday',
		institution_name: 'Mercury',
		mask: '4821',
		notes: 'Joint',
		hasAllocationRules
	});
	await open(`/accounts/${account.id}/edit`);
	await waitFor(async () => expect(await findField('Name')).toHaveValue('Everyday'));
	return account;
}

describe('editing an account', () => {
	it('saves the changes, including what was cleared, and returns to the account', async () => {
		const account = await openEdit();
		expect(screen.getByRole('heading', { level: 1, name: 'Edit account' })).toBeVisible();
		await waitFor(() => optionsOf(field('Bank (optional)')));
		expect(field('Bank (optional)')).toHaveDisplayValue('Mercury');
		expect(field('Last 4 digits (optional)')).toHaveValue('4821');
		expect(field('Notes (optional)')).toHaveValue('Joint');
		expect(screen.getByRole('link', { name: 'Cancel' })).toHaveAttribute(
			'href',
			`/accounts/${account.id}`
		);

		await type(field('Name'), 'Checking');
		await choose(field('Bank (optional)'), 'No bank');
		await type(field('Last 4 digits (optional)'), '1102');
		await press('Save changes');

		await waitFor(() => expect(destinations).toEqual([`/accounts/${account.id}`]));
		expect(account).toMatchObject({
			name: 'Checking',
			institution_name: null,
			mask: '1102',
			notes: 'Joint',
			status: 'active'
		});
	});

	it('links back to the account, by its name', async () => {
		const account = await openEdit();

		for (const link of [linkAbove('Everyday'), screen.getByRole('link', { name: 'Cancel' })]) {
			expect(link).toHaveAttribute('href', `/accounts/${account.id}`);
		}
		expect(screen.queryByRole('link', { name: 'All accounts' })).toBeNull();
	});

	it('links back to the account when it could not be loaded', async () => {
		backend.addDollar();
		const account = backend.addAccount({ name: 'Everyday' });
		backend.offline = true;
		await open(`/accounts/${account.id}/edit`);

		await screen.findByRole('button', { name: 'Try again' });
		expect(linkAbove('Account')).toHaveAttribute('href', `/accounts/${account.id}`);
		expect(screen.queryByRole('link', { name: 'All accounts' })).toBeNull();

		backend.offline = false;
		await press('Try again');
		await waitFor(() => {
			expect(linkAbove('Everyday')).toHaveAttribute('href', `/accounts/${account.id}`);
		});
	});

	it.each(['999', 'abc'])('only links to the list when account "%s" does not exist', async (id) => {
		backend.addDollar();
		await open(`/accounts/${id}/edit`);

		await screen.findByRole('heading', { level: 1, name: 'Account not found' });
		await settle();
		expect(linksAbove()).toEqual([]);
		const links = screen.getAllByRole('link').map((link) => link.getAttribute('href'));
		expect(links).toEqual(['/accounts']);
	});

	/** The edit page of an account at `bank`, when Ally and Chase have been used too. */
	async function openAt(bank: string | null) {
		backend.addDollar();
		backend.addAccount({ name: 'Visa', institution_name: 'Chase' });
		backend.addAccount({ name: 'Savings', institution_name: 'Ally' });
		const account = backend.addAccount({ name: 'Everyday', institution_name: bank });
		await open(`/accounts/${account.id}/edit`);
		await waitFor(async () => expect(await findField('Name')).toHaveValue('Everyday'));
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
		expect(account.institution_name).toBe(bank);
	});

	it('offers a bank that only an archived account uses', async () => {
		backend.addDollar();
		backend.addAccount({ name: 'Old savings', institution_name: 'Ally', status: 'archived' });
		const account = backend.addAccount({ name: 'Everyday' });
		await open(`/accounts/${account.id}/edit`);
		await waitFor(async () => expect(await findField('Name')).toHaveValue('Everyday'));

		await waitFor(() => {
			expect(optionsOf(field('Bank (optional)'))).toEqual(['No bank', 'Ally', 'Another bank…']);
		});
	});

	it.each([
		['Ally', 'Ally'],
		['No bank', null]
	])('changes the bank to "%s"', async (choice, saved) => {
		const { account, select } = await openAt('Mercury');
		await choose(select, choice);
		await press('Save changes');

		await waitFor(() => expect(destinations).toEqual([`/accounts/${account.id}`]));
		expect(account.institution_name).toBe(saved);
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

		await waitFor(() => expect(destinations).toEqual([`/accounts/${account.id}`]));
		expect(account.institution_name).toBe('Wells Fargo');
	});

	it('has a plain field for the bank when none has been used', async () => {
		backend.addDollar();
		const account = backend.addAccount({ name: 'Everyday' });
		await open(`/accounts/${account.id}/edit`);
		await waitFor(async () => expect(await findField('Name')).toHaveValue('Everyday'));
		await settle();

		await type(screen.getByRole('textbox', { name: 'Bank (optional)' }), 'Mercury');
		await press('Save changes');

		await waitFor(() => expect(account.institution_name).toBe('Mercury'));
	});

	it('needs a name', async () => {
		await openEdit();
		await type(field('Name'), '');
		await press('Save changes');

		await expectFieldError('Name', 'Enter a name');
		await settle();
		expect(backend.sent).toEqual([]);
	});

	it('archives without asking and returns to the list', async () => {
		const account = await openEdit();
		await press('Archive account');

		await waitFor(() => expect(destinations).toEqual(['/accounts']));
		expect(account.status).toBe('archived');
	});

	it.each([
		['Save changes', 'Archive account'],
		['Archive account', 'Save changes']
	])('allows nothing else while "%s" is running', async (action, other) => {
		await openEdit();
		await type(field('Name'), 'Checking');
		const release = backend.hold('PATCH', /accounts/);
		backend.failNext('PATCH', /accounts/, 'The database is locked');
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
		const account = await openEdit(true);
		await press('Archive account');

		await findAlert("Clear the account's allocation rules first");
		expect(destinations).toEqual([]);
		expect(account.status).toBe('active');
		expect(field('Name')).toHaveValue('Everyday');
	});
});
