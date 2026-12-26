import { screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import { PAGES } from './testing/fake-kit.svelte';
import { backend, expectAmount, open, pathTo, rowOf, settle, textOf } from './testing/harness';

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
