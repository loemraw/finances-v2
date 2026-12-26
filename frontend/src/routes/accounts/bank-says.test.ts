import { screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import type { Kind, StoredAccount } from './testing/fake-backend';
import type { StoredBankAccount } from '../banks/testing/fake-banks';
import {
	backend,
	banks,
	field,
	findAlert,
	open,
	pathTo,
	press,
	settle,
	textOf,
	type
} from './testing/harness';

/** What an account's page says when its bank and the books disagree. */

const YESTERDAY = '2026-12-23';

/** An account that a bank keeps, with what the books and the bank say it holds. */
function addSynced(
	inBooks: string,
	atBank: string,
	more: Partial<StoredBankAccount> = {},
	kind: Kind = 'checking'
): StoredAccount {
	const dollar = backend.assets.find(({ symbol }) => symbol === 'USD') ?? backend.addDollar();
	const account = backend.addAccount({ name: 'Everyday', bank: 'Chase', kind }, [
		[dollar, ['2026-12-01', inBooks, 'Opening balance']]
	]);
	const how = { account, date: YESTERDAY, ...more };
	banks.addConnection([banks.accountAt('Chase', 'TOTAL CHECKING', atBank, how)]);
	return account;
}

async function openAccount(account: StoredAccount, below = ''): Promise<void> {
	await open(pathTo(account, below));
	await screen.findByRole('heading', { level: 1, name: account.name });
	await settle();
}

const words = () => textOf(document.body);
const form = (asset = 'USD') => screen.findByRole('form', { name: `Update ${asset}` });

function expectNoDisagreement(): void {
	expect(words()).not.toMatch(/The bank has/);
	expect(screen.queryByRole('button', { name: 'Record it' })).toBeNull();
}

describe('when the bank and the books disagree', () => {
	it('says what the bank has, and records nothing by itself', async () => {
		await openAccount(addSynced('1200', '1234.56'));

		expect(words()).toContain('The bank has 1,234.56 USD as of Dec 23');
		expect(screen.getByRole('button', { name: 'Record it' })).toBeEnabled();
		expect(backend.sent).toEqual([]);
	});

	it('opens the update filled in, and is settled once it is saved', async () => {
		const account = addSynced('1200', '1234.56');
		await openAccount(account);
		await press('Record it');

		expect(field('Quantity', await form())).toHaveValue('1234.56');
		expect(field('As of', await form())).toHaveValue(YESTERDAY);
		await settle();
		expect(backend.sent).toEqual([]);

		await press('Save', await form());
		await waitFor(expectNoDisagreement);
		expect(backend.sent).toEqual([
			{
				method: 'POST',
				path: `/api/account/updates?id=${account.id}`,
				body: { asset: 'USD', quantity: '1234.56', date: YESTERDAY }
			}
		]);
	});

	it('keeps the sign of the books, so a debt stays one', async () => {
		await openAccount(addSynced('-400', '450.25', { owed: true }, 'credit_card'));

		expect(words()).toMatch(/The bank has [-\u2212]450\.25 USD as of Dec 23/);
		await press('Record it');
		expect(field('Quantity', await form())).toHaveValue('-450.25');
	});

	it("fills in the bank's figures also when the update is open already", async () => {
		await openAccount(addSynced('1200', '1234.56'), '?holding=USD');
		expect(field('Quantity', await form())).toHaveValue('1200');
		await press('Record it');

		await waitFor(async () => {
			expect(field('Quantity', await form())).toHaveValue('1234.56');
			expect(field('As of', await form())).toHaveValue(YESTERDAY);
		});
	});

	it('leaves the usual update as it is', async () => {
		await openAccount(addSynced('1200', '1234.56'));
		await press('Record it');
		await press('Cancel', await form());
		await press('Update USD');

		expect(field('Quantity', await form())).toHaveValue('1200');
		expect(field('As of', await form())).toHaveValue('2026-12-24');
	});

	it('is about the currency of the bank, not the first one in the account', async () => {
		backend.addDollar();
		const euro = backend.addAsset('EUR', 'Euro');
		backend.addPrice(euro, '1.1', '2026-12-01');
		const account = addSynced('5000', '700.5', { asset: 'EUR', balance: '700.75' });
		backend.addTransaction(account, euro, ['2026-12-02', '600', 'Transfer']);
		await openAccount(account);

		expect(words()).toContain('The bank has 700.75 EUR as of Dec 23');
		await press('Record it');
		expect(field('Quantity', await form('EUR'))).toHaveValue('700.75');
	});

	it('keeps what was filled in when it is refused', async () => {
		await openAccount(addSynced('1200', '1234.56'));
		await press('Record it');
		await type(field('Note (optional)', await form()), 'Checked');
		backend.failNext('POST', /updates/, 'The disk is full');
		await press('Save', await form());

		await findAlert('The disk is full');
		expect(field('Quantity', await form())).toHaveValue('1234.56');
		expect(field('As of', await form())).toHaveValue(YESTERDAY);
		expect(field('Note (optional)', await form())).toHaveValue('Checked');
		expect(words()).toContain('The bank has 1,234.56 USD');
	});
});

describe('nothing is said about the bank', () => {
	it.each([
		{ when: 'it agrees', add: () => addSynced('1234.56', '1234.56') },
		{
			when: 'the server sees no difference, whatever the figures',
			add: () => addSynced('1200', '1234.56', { differs: false })
		},
		{
			when: "it isn't an everyday account",
			add: () => addSynced('1200', '1234.56', {}, 'investments')
		},
		{
			when: 'no bank keeps the account',
			add: () => {
				const account = addSynced('1200', '1234.56');
				banks.connections = [];
				return account;
			}
		}
	])('when $when', async ({ add }) => {
		await openAccount(add());
		expectNoDisagreement();
	});
});
