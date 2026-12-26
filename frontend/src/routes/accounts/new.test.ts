import { fireEvent, screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	canLeaveByCancel,
	choose,
	destinations,
	expectFieldError,
	field,
	findAlert,
	findField,
	linkAbove,
	noField,
	open,
	optionsOf,
	press,
	settle,
	type
} from './testing/harness';

async function openForm(): Promise<void> {
	await open('/accounts/new');
	await findField('Name');
}

async function expectOpened(name: string): Promise<void> {
	await waitFor(() => expect(destinations).toHaveLength(1));
	const account = backend.accounts.find((a) => a.name === name);
	expect(destinations).toEqual([`/accounts/${account?.id}`]);
}

describe('adding an account', () => {
	it('needs only a name', async () => {
		backend.addDollar();
		await openForm();
		expect(screen.getByRole('heading', { level: 1, name: 'Add account' })).toBeVisible();
		expect(linkAbove('All accounts')).toHaveAttribute('href', '/accounts');
		expect(screen.getByRole('link', { name: 'Cancel' })).toHaveAttribute('href', '/accounts');

		await type(field('Name'), 'Everyday');
		await press('Add account');

		await expectOpened('Everyday');
		expect(backend.sent).toEqual([
			{ method: 'POST', path: '/api/accounts', body: { name: 'Everyday' } }
		]);
	});

	it('describes the account and nothing in it, and sends exactly what was typed', async () => {
		backend.addDollar();
		backend.addAsset('Total Market ETF', 'VTI');
		await openForm();
		await settle();
		const fields = document.body.querySelectorAll('input, select, textarea');
		expect(fields).toHaveLength(4);

		await type(field('Name'), 'Visa');
		// Without any bank to choose from yet, it is only a text field.
		await type(screen.getByRole('textbox', { name: 'Bank (optional)' }), 'Chase');
		await type(field('Last 4 digits (optional)'), '9014');
		await type(field('Notes (optional)'), 'Joint');
		await press('Add account');

		await expectOpened('Visa');
		expect(backend.sent).toEqual([
			{
				method: 'POST',
				path: '/api/accounts',
				body: { name: 'Visa', institution_name: 'Chase', mask: '9014', notes: 'Joint' }
			}
		]);
	});

	it('leads to the page of the new account, ready for a holding', async () => {
		backend.addDollar();
		await openForm();
		await type(field('Name'), 'Everyday');
		await press('Add account');
		await expectOpened('Everyday');

		await open(destinations[0]!);

		expect(await screen.findByRole('heading', { level: 1, name: 'Everyday' })).toBeVisible();
		expect(await screen.findByRole('form', { name: 'Add holding' })).toBeVisible();
	});

	/** The form, when Chase, eTrade and Mercury have been used, with everything needed filled in. */
	async function openWithBanks(): Promise<HTMLElement> {
		backend.addDollar();
		for (const [name, bank] of [
			['Checking', 'Mercury'],
			['Visa', 'Chase'],
			['Cash', null],
			['Trading', 'eTrade'],
			['Sapphire', 'Chase']
		] as const) {
			backend.addAccount({ name, institution_name: bank });
		}
		await openForm();
		await type(field('Name'), 'Everyday');
		await waitFor(() => optionsOf(field('Bank (optional)')));
		return field('Bank (optional)');
	}

	const savedBank = () => backend.accounts.find((a) => a.name === 'Everyday')?.institution_name;

	it('offers the banks already used, once each and in order', async () => {
		const bank = await openWithBanks();

		expect(optionsOf(bank)).toEqual(['No bank', 'Chase', 'eTrade', 'Mercury', 'Another bank…']);
		expect(bank).toHaveDisplayValue('No bank');
		expect(noField('Bank name')).toBe(true);
	});

	it('offers a bank that only an archived account uses', async () => {
		backend.addDollar();
		backend.addAccount({ name: 'Old savings', institution_name: 'Ally', status: 'archived' });
		await openForm();

		await waitFor(() => {
			expect(optionsOf(field('Bank (optional)'))).toEqual(['No bank', 'Ally', 'Another bank…']);
		});
	});

	it.each([
		['no bank, when none is chosen', null, null],
		['no bank, when that is chosen', 'No bank', null],
		['a bank already used, by its exact name', 'eTrade', 'eTrade']
	])('saves %s', async (_, choice, saved) => {
		const bank = await openWithBanks();
		if (choice === 'No bank') await choose(bank, 'Chase');
		if (choice !== null) await choose(bank, choice);
		expect(noField('Bank name')).toBe(true);
		await press('Add account');

		await expectOpened('Everyday');
		expect(savedBank()).toBe(saved);
	});

	it('asks for the name of another bank, and saves it', async () => {
		const bank = await openWithBanks();
		await choose(bank, 'Another bank…');
		await type(await findField('Bank name'), 'Wells Fargo');
		await press('Add account');

		await expectOpened('Everyday');
		expect(savedBank()).toBe('Wells Fargo');
	});

	it('forgets the name of another bank when "No bank" is chosen after all', async () => {
		const bank = await openWithBanks();
		await choose(bank, 'Another bank…');
		await type(await findField('Bank name'), 'Wells Fargo');
		await choose(bank, 'No bank');
		await waitFor(() => expect(noField('Bank name')).toBe(true));
		await press('Add account');

		await expectOpened('Everyday');
		expect(savedBank()).toBeNull();
	});

	it.each(['', ' '])('refuses "%s" as the name of another bank', async (name) => {
		const bank = await openWithBanks();
		await choose(bank, 'Another bank…');
		await type(await findField('Bank name'), name);
		await press('Add account');

		await expectFieldError('Bank name', "Enter the bank's name");
		await settle();
		expect(backend.sent).toEqual([]);
	});

	it('cannot be cancelled while it is saving', async () => {
		backend.addDollar();
		await openForm();
		await type(field('Name'), 'Everyday');
		const release = backend.hold('POST', /accounts$/);
		backend.failNext('POST', /accounts$/, 'The database is locked');
		expect(await canLeaveByCancel()).toBe(true);

		await press('Add account');
		await settle();
		expect(await canLeaveByCancel()).toBe(false);

		release();
		await findAlert('The database is locked');
		expect(await canLeaveByCancel()).toBe(true);
	});

	it('saves once when the button is pressed twice', async () => {
		backend.addDollar();
		await openForm();
		await type(field('Name'), 'Everyday');
		const release = backend.hold('POST', /accounts$/);
		const button = screen.getByRole('button', { name: 'Add account' });

		await fireEvent.click(button);
		await fireEvent.click(button);
		release();

		await expectOpened('Everyday');
		await settle();
		expect(backend.sent).toHaveLength(1);
		expect(destinations).toHaveLength(1);
	});

	it('points at every field that needs correcting', async () => {
		backend.addDollar();
		await openForm();
		await type(field('Last 4 digits (optional)'), '12345');
		await press('Add account');

		await expectFieldError('Name', 'Enter a name');
		await expectFieldError('Last 4 digits (optional)', 'Enter only the last 4 digits');
		await settle();
		expect(backend.sent).toEqual([]);
	});

	it("keeps the form and shows the backend's own validation message", async () => {
		backend.addDollar();
		await openForm();
		await type(field('Name'), 'x'.repeat(121));
		await type(field('Notes (optional)'), 'Joint');
		await press('Add account');

		await findAlert('name must be at most 120 characters');
		expect(screen.getByRole('alert')).not.toHaveTextContent('[object Object]');
		expect(field('Notes (optional)')).toHaveValue('Joint');
	});

	it('keeps the form when the app is unreachable', async () => {
		backend.addDollar();
		await openForm();
		await type(field('Name'), 'Everyday');
		backend.offline = true;
		await press('Add account');

		await findAlert("Couldn't reach the app. Check that it's running, then try again.");
		expect(field('Name')).toHaveValue('Everyday');

		backend.offline = false;
		await press('Add account');
		await expectOpened('Everyday');
	});
});
