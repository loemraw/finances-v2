import { screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	canLeaveByCancel,
	destinations,
	expectFieldError,
	expectOthers,
	field,
	findAlert,
	findField,
	open,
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
		expect(field('Bank (optional)')).toHaveValue('Mercury');
		expect(field('Last 4 digits (optional)')).toHaveValue('4821');
		expect(field('Notes (optional)')).toHaveValue('Joint');
		expect(screen.getByRole('link', { name: 'Cancel' })).toHaveAttribute(
			'href',
			`/accounts/${account.id}`
		);

		await type(field('Name'), 'Checking');
		await type(field('Bank (optional)'), '');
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
