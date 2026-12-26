import { fireEvent, screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	canLeaveByCancel,
	choose,
	destinations,
	expectFieldError,
	expectLeadsTo,
	field,
	findAlert,
	findField,
	linkAbove,
	noField,
	open,
	optionsOf,
	pathTo,
	press,
	settle,
	type
} from './testing/harness';

/** What an account can be, as people read it and as it is sent, and where hledger keeps it. */
const KINDS = [
	['Checking', 'checking', 'Assets'],
	['Savings', 'savings', 'Assets'],
	['Credit card', 'credit_card', 'Liabilities'],
	['Loan', 'loan', 'Liabilities'],
	['Investments', 'investments', 'Assets'],
	['Something else', 'other', 'Assets']
] as const;

async function openForm(kind = 'Checking'): Promise<void> {
	await open('/accounts/new');
	await findField('Name');
	await choose(field('What is it?'), kind);
}

async function expectOpened(name: string): Promise<void> {
	await waitFor(() => expect(destinations).toHaveLength(1));
	expect(destinations).toEqual([pathTo(backend.accountCalled(name)!)]);
}

const post = (body: object) => ({ method: 'POST', path: '/api/accounts', body });

describe('adding an account', () => {
	it('needs only a name and what it is', async () => {
		backend.addDollar();
		await openForm();
		expect(screen.getByRole('heading', { level: 1, name: 'Add account' })).toBeVisible();
		expectLeadsTo(linkAbove('All accounts'), '/accounts');
		expectLeadsTo(screen.getByRole('link', { name: 'Cancel' }), '/accounts');

		await type(field('Name'), 'Everyday');
		await press('Add account');

		await expectOpened('Everyday');
		expect(backend.sent).toEqual([post({ name: 'Everyday', kind: 'checking' })]);
	});

	it('describes the account and nothing in it, and sends exactly what was typed', async () => {
		backend.addDollar();
		backend.addAsset('VTI', 'Total Market ETF');
		await openForm('Credit card');
		await settle();
		// The name, the bank, the last digits and what it is.
		expect(document.body.querySelectorAll('input, select, textarea')).toHaveLength(4);

		await type(field('Name'), 'Visa');
		// Without any bank to choose from yet, it is only a text field.
		await type(screen.getByRole('textbox', { name: 'Bank (optional)' }), 'Chase');
		await type(field('Last 4 digits (optional)'), '9014');
		await press('Add account');

		await expectOpened('Visa');
		expect(backend.sent).toEqual([
			post({ name: 'Visa', bank: 'Chase', last4: '9014', kind: 'credit_card' })
		]);
	});

	it('can be any of six kinds, and is none of them until one is chosen', async () => {
		backend.addDollar();
		await open('/accounts/new');

		const kind = await findField('What is it?');
		expect(optionsOf(kind)).toEqual(['Choose…', ...KINDS.map(([name]) => name)]);
		expect(kind).toHaveDisplayValue('Choose…');
	});

	it('has to be told what it is', async () => {
		backend.addDollar();
		await open('/accounts/new');
		await type(await findField('Name'), 'Everyday');
		await press('Add account');

		await expectFieldError('What is it?', 'Choose what it is');
		await settle();
		expect(backend.sent).toEqual([]);
		expect(field('Name')).toHaveValue('Everyday');

		await choose(field('What is it?'), 'Savings');
		await press('Add account');
		await expectOpened('Everyday');
		expect(backend.sent).toEqual([post({ name: 'Everyday', kind: 'savings' })]);
	});

	it.each(KINDS)('sends "%s" as %s, and opens it in %s', async (name, kind, root) => {
		backend.addDollar();
		await openForm(name);
		await type(field('Name'), 'Mine');
		await press('Add account');

		await expectOpened('Mine');
		expect(backend.sent).toEqual([post({ name: 'Mine', kind })]);
		expect(destinations).toEqual([pathTo(`${root}:Mine`)]);
	});

	it('leads to the page of the new account, ready for a holding', async () => {
		backend.addDollar();
		await openForm();
		await type(field('Name'), 'Everyday');
		await type(field('Bank (optional)'), 'Ally Bank');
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
			backend.addAccount({ name, bank });
		}
		await openForm();
		await type(field('Name'), 'Everyday');
		await waitFor(() => optionsOf(field('Bank (optional)')));
		return field('Bank (optional)');
	}

	const savedBank = () => backend.accountCalled('Everyday')?.bank;

	it('offers the banks already used, once each and in order', async () => {
		const bank = await openWithBanks();

		expect(optionsOf(bank)).toEqual(['No bank', 'Chase', 'eTrade', 'Mercury', 'Another bank…']);
		expect(bank).toHaveDisplayValue('No bank');
		expect(noField('Bank name')).toBe(true);
	});

	it('offers a bank that only an archived account uses', async () => {
		backend.addDollar();
		backend.addAccount({ name: 'Old savings', bank: 'Ally', closed: '2026-03-01' });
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

	it('keeps the form and says so when the bank already has an account with the name', async () => {
		await openWithBanks();
		await type(field('Name'), 'Visa');
		await choose(field('Bank (optional)'), 'Chase');
		await choose(field('What is it?'), 'Savings');
		backend.accountCalled('Visa')!.kind = 'savings';
		await press('Add account');

		await findAlert('There is already an account called Visa at Chase');
		expect(field('Name')).toHaveValue('Visa');
		expect(field('What is it?')).toHaveDisplayValue('Savings');
		expect(destinations).toEqual([]);
	});

	it('keeps the form and points out a name that would break the books', async () => {
		backend.addDollar();
		await openForm();
		await type(field('Name'), 'Joint: savings');
		await press('Add account');
		await settle();

		// The page may know the rule itself, or show the reason of the backend.
		const isMarked = field('Name').getAttribute('aria-invalid') === 'true';
		expect(isMarked || screen.queryByRole('alert') !== null).toBe(true);
		expect(field('Name')).toHaveValue('Joint: savings');
		expect(backend.accounts).toEqual([]);
	});

	it("keeps the form and shows the backend's own validation message", async () => {
		backend.addDollar();
		await openForm();
		await type(field('Name'), 'Everyday');
		await type(field('Last 4 digits (optional)'), '9014');
		const detail = [{ type: 'value_error', loc: ['body', 'name'], msg: 'name is too long' }];
		backend.failNext('POST', /accounts$/, detail, 422);
		await press('Add account');

		await findAlert('name is too long');
		expect(screen.getByRole('alert')).not.toHaveTextContent('[object Object]');
		expect(field('Last 4 digits (optional)')).toHaveValue('9014');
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
