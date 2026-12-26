import { screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import { diffOf } from './testing/fake-backend';
import { PAGES } from './testing/fake-kit.svelte';
import {
	backend,
	choose,
	destinations,
	expectAmount,
	field,
	fillInMain,
	findAlert,
	findAlertAsWritten,
	findField,
	open,
	openMainForm,
	pathTo,
	press,
	rowOf,
	settle,
	statusText,
	submitOf,
	textOf,
	type
} from './testing/harness';

/** Books that were edited by hand and don't pass hledger's check. */

const PROBLEM = [
	'hledger: Error: /books/2026.journal:12-14:',
	'12 | 2026-12-01 Rent',
	'   |     Assets:Ally Bank:Everyday      -900 USD',
	'   |     Expenses:Rent                  950 USD',
	'',
	'This transaction is unbalanced.'
].join('\n');

function expectProblem(): void {
	const words = textOf(document.body);
	expect(words).toContain('2026.journal:12');
	expect(words).toContain('This transaction is unbalanced.');
}

const noProblem = () => expect(textOf(document.body)).not.toMatch(/2026\.journal|unbalanced/);

function addAccount() {
	const dollar = backend.addDollar();
	return backend.addAccount({ name: 'Everyday', bank: 'Ally Bank' }, [
		[dollar, ['2026-12-15', '100']]
	]);
}

const addresses = Object.keys(PAGES)
	.filter((route) => route !== '/') // which only leads to another page
	.map((route) => route.replace('[id]', encodeURIComponent('Assets:Ally Bank:Everyday')));

describe('when the books have a problem', () => {
	it('finds the pages to try', () => {
		expect(addresses).toContain('/accounts');
		expect(addresses).toContain('/history');
	});

	it.each(addresses)('says what hledger says, with file and line, on %s', async (path) => {
		addAccount();
		backend.problem = PROBLEM;
		await open(path, true);

		await waitFor(expectProblem);
		expect(screen.getByRole('heading', { level: 1 })).toBeVisible();
	});

	it('still shows what can be read', async () => {
		addAccount();
		backend.problem = PROBLEM;
		await open('/accounts', true);

		const table = await screen.findByRole('table', { name: 'Accounts' });
		expectAmount(textOf(rowOf(table, 'Everyday')), '$100.00');
		expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
	});

	it('says nothing when there is none', async () => {
		addAccount();
		await open('/accounts', true);
		await settle();

		noProblem();
	});

	it('notices one that comes up, and its end, on the way to another page', async () => {
		const account = addAccount();
		await open('/accounts', true);
		await settle();

		backend.problem = PROBLEM;
		await open(pathTo(account), true);
		await waitFor(expectProblem);

		backend.problem = null;
		await open('/accounts', true);
		await waitFor(noProblem);
	});
});

describe('a save while the books have a problem', () => {
	const ACCOUNT = pathTo('Assets:Ally Bank:Everyday');

	const SAVES: { what: string; path: string; button: string; fill: () => Promise<void> }[] = [
		{
			what: 'an update',
			path: ACCOUNT,
			button: 'Save',
			fill: async () => {
				await press('Update USD');
				await type(await findField('Quantity'), '45');
				await type(field('Note (optional)'), 'Statement');
			}
		},
		{
			what: 'a new holding',
			path: ACCOUNT,
			button: 'Save holding',
			fill: async () => {
				await press('Add holding');
				await choose(await findField("What's in it?"), 'Something new…');
				await type(await findField('What is it?'), 'Boat');
				await type(field('Price of one (USD, optional)'), '12,000');
			}
		},
		{
			what: 'a new account',
			path: '/accounts/new',
			button: 'Add account',
			fill: async () => {
				await type(await findField('Name'), 'Rainy day');
				await choose(field('What is it?'), 'Savings');
			}
		},
		{
			what: 'a changed account',
			path: `${ACCOUNT}/edit`,
			button: 'Save changes',
			fill: async () => type(await findField('Name'), 'Checking')
		}
	];

	const typed = () =>
		[...document.querySelectorAll<HTMLInputElement>('input, select')].map((input) => input.value);

	/** Runs into a problem that came up after the page was opened, so nothing else shows it. */
	async function expectRefused(save: () => Promise<void>): Promise<void> {
		const before = typed();
		noProblem();
		backend.problem = PROBLEM;
		await save();

		await findAlert('2026.journal:12');
		await findAlert('This transaction is unbalanced.');
		await settle();
		expect(typed()).toEqual(before);
		expect(backend.sent).toHaveLength(1);
		expect(backend.saved).toEqual([]);
		expect(destinations).toEqual([]);
		expect(statusText()).not.toMatch(/saved/i);
	}

	it.each(SAVES)('is refused with what hledger says, for $what', async ({ path, button, fill }) => {
		addAccount();
		await open(path);
		await fill();
		await settle();

		await expectRefused(() => press(button));
	});

	it('is refused with what hledger says, for the main asset', async () => {
		await open('/accounts');
		const form = await openMainForm();
		await fillInMain(form, 'EUR', 'Euro');

		await expectRefused(async () => submitOf(form).click());
	});

	it.each<{ where: string; path: string; prepare: () => Promise<void>; button: string }>([
		...SAVES.map(({ what, path, fill, button }) => ({
			...{ where: `the form for ${what}`, path, button },
			prepare: fill
		})),
		{
			where: 'the question whether to delete an entry',
			path: ACCOUNT,
			prepare: () => press('Delete entry for Dec 15, 2026'),
			button: 'Delete entry'
		}
	])(
		'shows the message as hledger wrote it, at $where',
		async ({ path, prepare: before, button }) => {
			addAccount();
			await open(path);
			await before();
			await screen.findByRole('button', { name: button });
			await settle();
			backend.problem = PROBLEM;

			await press(button);

			await findAlertAsWritten(PROBLEM);
			expect(backend.saved).toEqual([]);
		}
	);

	it('shows the message as hledger wrote it, at the main asset', async () => {
		await open('/accounts');
		const form = await openMainForm();
		await fillInMain(form, 'EUR', 'Euro');
		backend.problem = PROBLEM;

		submitOf(form).click();

		await findAlertAsWritten(PROBLEM);
	});

	it('shows the message as hledger wrote it, when undoing a change', async () => {
		const diff = diffOf('2026.journal', { added: ['2026-12-24 Statement'] });
		backend.addChange({ at: '2026-12-24T12:00:00Z', message: 'Update Checking', diff });
		await open('/history');
		const undo = await screen.findByRole('button', { name: /^undo/i });
		backend.problem = PROBLEM;

		undo.click();

		await findAlertAsWritten(PROBLEM);
		expect(backend.saved).toEqual([]);
	});
});
