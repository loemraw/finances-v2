import { screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	choose,
	close,
	expectAmount,
	field,
	findAlert,
	findField,
	linkAbove,
	open,
	optionsOf,
	prepare,
	press,
	rowOf,
	settle,
	statusText,
	textOf,
	type
} from './testing/harness';
import type { StoredAccount } from './testing/fake-backend';

const NOV_15 = '2026-11-15T12:00:00Z';
const DEC_15 = '2026-12-15T12:00:00Z';

/** Two accounts that hold the same two assets, so that one can be mistaken for the other. */
function addAccounts(): { brokerage: StoredAccount; roth: StoredAccount } {
	const dollar = backend.addDollar();
	const etf = backend.addAsset('Total Market ETF', 'VTI');
	backend.addRate(etf, '295', DEC_15);
	return {
		brokerage: backend.addAccount({ name: 'Brokerage', institution_name: 'Vanguard' }, [
			[etf, [NOV_15, '40.5', 'First buy'], [DEC_15, '42.1', 'Second buy']],
			[dollar, [DEC_15, '1850.75', 'Statement']]
		]),
		roth: backend.addAccount({ name: 'Roth', institution_name: 'Fidelity' }, [
			[etf, [DEC_15, '7', 'Rollover']],
			[dollar, [DEC_15, '12.5', 'Dividend']]
		])
	};
}

const table = (name: string) => screen.getByRole('table', { name });
const heading = (name: string) => screen.getByRole('heading', { level: 1, name });

/** The pages, and what each shows as soon as it is there. */
const PAGES: { page: string; path: (id: number, holding: number) => string; shows: () => void }[] =
	[
		{
			page: 'the list',
			path: () => '/accounts',
			shows: () => {
				heading('Accounts');
				expectAmount(textOf(rowOf(table('Accounts'), 'Brokerage')), '$14,270.25');
				expectAmount(textOf(document.body), '$16,347.75'); // net worth
			}
		},
		{
			page: '"Add account"',
			path: () => '/accounts/new',
			shows: () => {
				heading('Add account');
				linkAbove('All accounts');
				expect(field('Name')).toHaveValue('');
				expect(optionsOf(field('Bank (optional)'))).toContain('Vanguard');
			}
		},
		{
			page: 'an account',
			path: (id) => `/accounts/${id}`,
			shows: () => {
				heading('Brokerage');
				linkAbove('All accounts');
				expectAmount(textOf(rowOf(table('Holdings'), 'VTI')), '$12,419.50');
				expect(table('History')).toHaveTextContent(/Second buy|Statement/);
			}
		},
		{
			page: 'an account with a form to open',
			path: (id, holding) => `/accounts/${id}?holding=${holding}`,
			shows: () => {
				const form = screen.getByRole('form', { name: 'Update USD' });
				expect(field('Quantity', form)).toHaveValue('1850.75');
				expect(table('History')).toHaveTextContent('Statement');
				expect(field('Holding')).toHaveDisplayValue(/USD|US Dollar/);
			}
		},
		{
			page: '"Edit account"',
			path: (id) => `/accounts/${id}/edit`,
			shows: () => {
				heading('Edit account');
				linkAbove('Brokerage');
				expect(field('Name')).toHaveValue('Brokerage');
				expect(field('Bank (optional)')).toHaveDisplayValue('Vanguard');
			}
		}
	];

/** Everything on the page that someone would see change. */
function look() {
	return {
		words: textOf(document.body),
		links: screen
			.queryAllByRole('link')
			.map((link) => [link.textContent, link.getAttribute('href')]),
		choices: screen.queryAllByRole('combobox').map(optionsOf),
		values: [...document.querySelectorAll('input, select, textarea')].map(
			(input) => (input as HTMLInputElement).value
		)
	};
}

/** Shows what was prepared, with nothing answered any more, and checks that it never changes. */
async function expectComplete(show: () => Promise<void>, shows: () => void): Promise<void> {
	const byHand = backend.answerByHand();
	try {
		await show();
		expect(document.body).not.toHaveTextContent('Loading');
		shows();
		const first = look();
		byHand.stop();
		await settle();
		expect(look()).toEqual(first);
	} finally {
		byHand.stop();
	}
}

describe('loading a page', () => {
	const openAddress = (page: (typeof PAGES)[number]) => {
		const { brokerage } = addAccounts();
		return page.path(brokerage.id, brokerage.holdings[1]!.id);
	};

	it.each(PAGES)('has everything for $page before showing it', async (page) => {
		const path = openAddress(page);
		await expectComplete(await prepare(path), page.shows);
	});

	it.each(['/accounts', '/accounts/new', '/accounts/20'])(
		'knows before showing %s that there is no main currency, without asking for values',
		async (path) => {
			backend.addAccount({ name: 'Everyday' });
			const show = await prepare(path);
			expect(backend.reads).toContain('/api/settings');

			await expectComplete(show, () => heading('Choose your main currency'));
			expect(backend.reads.filter((read) => read.includes('valuation'))).toEqual([]);
		}
	);

	it.each(PAGES)('asks for everything for $page in at most two rounds', async (page) => {
		const path = openAddress(page);
		const byHand = backend.answerByHand();
		let done = false;
		const loading = prepare(path).finally(() => (done = true));
		const rounds: string[][] = [];
		for (let turn = 0; turn < 20 && !done; turn++) {
			// Long enough for everything that doesn't wait for an answer to be asked for.
			for (let i = 0; i < 20; i++) await new Promise((resolve) => setTimeout(resolve, 0));
			const answered = byHand.answer();
			if (answered.length > 0) rounds.push(answered);
		}
		await loading;
		byHand.stop();

		expect(rounds.length, JSON.stringify(rounds, null, 2)).toBeGreaterThan(0);
		expect(rounds.length, JSON.stringify(rounds, null, 2)).toBeLessThanOrEqual(2);
		// These depend on nothing, so none of them waits for another.
		const independent = /\/api\/(settings|assets|accounts|accounts\/\d+)(\?.*)?$/;
		expect((rounds[1] ?? []).filter((request) => independent.test(request))).toEqual([]);
		if (page.page.startsWith('an account')) {
			expect(rounds.flat()).toContainEqual(expect.stringMatching(/\/snapshots(\?.*)?$/));
		}
	});

	it.each(PAGES)('shows $page with "Try again" whichever request fails', async (page) => {
		const path = openAddress(page);
		await prepare(path);
		const asked = [...new Set(backend.reads)];
		expect(asked).not.toEqual([]);

		for (const request of asked) {
			const { pathname } = new URL(request, window.location.href);
			backend.failNext('GET', new RegExp(`^${pathname}$`), `No answer for ${pathname}`);
			await (
				await prepare(path)
			)();
			await findAlert(`No answer for ${pathname}`);

			await press('Try again');
			await waitFor(page.shows);
			await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
			close();
		}
	});

	it.each(PAGES)('shows $page when the app is back after being unreachable', async (page) => {
		const path = openAddress(page);
		backend.offline = true;
		const show = await prepare(path);
		expect(backend.reads).not.toEqual([]);
		await show();
		await findAlert("Couldn't reach the app. Check that it's running, then try again.");

		backend.offline = false;
		await press('Try again');
		await waitFor(page.shows);
		await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
	});

	it.each(['/accounts/999', '/accounts/abc', '/accounts/999/edit', '/accounts/abc/edit'])(
		'knows before showing %s that there is no such account',
		async (path) => {
			addAccounts();
			await expectComplete(await prepare(path), () => heading('Account not found'));
		}
	);
});

describe('choosing another holding in the history', () => {
	/** An account with three holdings, showing the history of the first. */
	async function openThree() {
		const dollar = backend.addDollar();
		const account = backend.addAccount({ name: 'Brokerage' }, [
			[backend.addAsset('Bond', 'BND'), [DEC_15, '3', 'Bond note']],
			[backend.addAsset('Coin', 'BTC'), [DEC_15, '4', 'Coin note']],
			[dollar, [DEC_15, '5', 'Dollar note']]
		]);
		await open(`/accounts/${account.id}?holding=${account.holdings[0]!.id}`);
		await waitFor(() => expect(table('History')).toHaveTextContent('Bond note'));
		const picker = await findField('Holding');
		const pickOption = (name: RegExp) =>
			choose(
				picker,
				optionsOf(picker).find((option) => name.test(option))!
			);
		const hold = (index: number) =>
			backend.hold('GET', new RegExp(`/holdings/${account.holdings[index]!.id}/snapshots$`));
		return { pickOption, hold };
	}

	it('keeps the old entries until the new ones arrive', async () => {
		const { pickOption, hold } = await openThree();
		const release = hold(1);

		await pickOption(/Coin|BTC/);
		await settle();
		await new Promise((resolve) => setTimeout(resolve, 50));
		expect(table('History')).toHaveTextContent('Bond note');
		expect(document.body).not.toHaveTextContent('Loading');

		release();
		await waitFor(() => expect(table('History')).toHaveTextContent('Coin note'));
		expect(table('History')).not.toHaveTextContent('Bond note');
	});

	it('allows no old entry to be deleted until the new ones arrive', async () => {
		const { pickOption, hold } = await openThree();
		const name = 'Delete entry for Dec 15, 2026';
		expect(screen.getByRole('button', { name })).toBeEnabled();
		const release = hold(1);

		await pickOption(/Coin|BTC/);
		await settle();
		expect(table('History')).toHaveTextContent('Bond note');
		expect(screen.getByRole('button', { name })).toBeDisabled();

		release();
		await waitFor(() => expect(table('History')).toHaveTextContent('Coin note'));
		await waitFor(() => expect(screen.getByRole('button', { name })).toBeEnabled());
	});

	it('ends with the one chosen last, whichever arrives last', async () => {
		const { pickOption, hold } = await openThree();
		const release = hold(1);

		await pickOption(/Coin|BTC/);
		await pickOption(/Dollar|USD/);
		await waitFor(() => expect(table('History')).toHaveTextContent('Dollar note'));
		release();
		await settle();

		expect(table('History')).toHaveTextContent('Dollar note');
		expect(table('History')).not.toHaveTextContent('Coin note');
		expect(field('Holding')).toHaveDisplayValue(/Dollar|USD/);
	});
});

describe('going from one account to another', () => {
	async function openUpdate(quantity: string, price?: string): Promise<HTMLElement> {
		await press('Update VTI');
		const form = await screen.findByRole('form', { name: 'Update VTI' });
		await type(field('Quantity', form), quantity);
		if (price) await type(field('Price of one (USD)', form), price);
		return form;
	}

	/** That the other account is shown, with nothing left of what was done in the first. */
	async function expectOnlyRoth(): Promise<void> {
		heading('Roth');
		expect(screen.queryByRole('form')).toBeNull();
		expect(screen.queryByRole('alert')).toBeNull();
		expect(statusText().trim()).toBe('');
		expect(screen.queryByRole('button', { name: /Try again|Keep entry|Delete entry$/ })).toBeNull();
		expectAmount(textOf(rowOf(table('Holdings'), 'VTI')), '7');
		expectAmount(textOf(rowOf(table('Holdings'), 'USD')), '12.5');
		expect(table('History')).toHaveTextContent(/Rollover|Dividend/);
		const theirs = /Brokerage|Vanguard|42\.1|40\.5|1,850\.75|First buy|Second buy|Statement|1234/;
		expect(textOf(document.body)).not.toMatch(theirs);
		for (const button of screen.getAllByRole('button')) expect(button).toBeEnabled();

		await press('Update VTI');
		const form = await screen.findByRole('form', { name: 'Update VTI' });
		expect(field('Quantity', form)).toHaveValue('7');
		expect(field('Note (optional)', form)).toHaveValue('');
	}

	it.each<{ what: string; leaving: () => Promise<void> }>([
		{
			what: 'a form that was filled in',
			leaving: async () => {
				await type(field('Note (optional)', await openUpdate('1234')), 'Mine');
			}
		},
		{
			what: 'a form to add a holding',
			leaving: async () => {
				await press('Add holding');
				const form = await screen.findByRole('form', { name: 'Add holding' });
				await type(await findField('How many?', form), '1234');
			}
		},
		{
			what: 'a message about a save',
			leaving: async () => {
				await press('Save', await openUpdate('1234'));
				await waitFor(() => expect(statusText()).toMatch(/saved/i));
				await settle();
			}
		},
		{
			what: 'a save that failed',
			leaving: async () => {
				backend.failNext('POST', /snapshots$/, 'The database is locked');
				await press('Save', await openUpdate('1234'));
				await findAlert('The database is locked');
			}
		},
		{
			what: 'a save that was only half done',
			leaving: async () => {
				backend.failNext('POST', /rates$/, 'The database is locked');
				await press('Save', await openUpdate('1234', '300'));
				await findAlert("The quantity was saved, but the price wasn't");
				await settle();
			}
		},
		{
			what: 'a refresh that failed',
			leaving: async () => {
				backend.offlineAfterSave = true;
				await press('Save', await openUpdate('1234'));
				await waitFor(() => expect(statusText()).toMatch(/couldn't refresh/i));
				await settle();
				backend.offline = false;
			}
		},
		{
			what: 'a question about deleting an entry',
			leaving: async () => {
				await press('Delete entry for Dec 15, 2026');
				await screen.findByRole('button', { name: 'Keep entry' });
			}
		}
	])('leaves nothing of $what', async ({ leaving }) => {
		const { brokerage, roth } = addAccounts();
		await open(`/accounts/${brokerage.id}`);
		await leaving();

		await open(`/accounts/${roth.id}`);
		await settle();
		await expectOnlyRoth();
	});

	it.each<{ what: string; method: string; path: RegExp }>([
		{ what: 'a save', method: 'POST', path: /snapshots$/ },
		{ what: 'the refresh after a save', method: 'GET', path: /./ }
	])('leaves nothing of $what that finishes afterwards', async ({ method, path }) => {
		const { brokerage, roth } = addAccounts();
		await open(`/accounts/${brokerage.id}`);
		const form = await openUpdate('1234');
		await settle();
		const show = await prepare(`/accounts/${roth.id}`);
		const release = backend.hold(method, path);
		await press('Save', form);
		await waitFor(() => expect(backend.sent).toHaveLength(1));
		if (method === 'GET') await waitFor(() => expect(backend.saved).toHaveLength(1));

		await show();
		release();
		await settle();

		await expectOnlyRoth();
	});

	it('shows the other account at once, and completely', async () => {
		const { brokerage, roth } = addAccounts();
		await open(`/accounts/${brokerage.id}`);
		await settle();

		const show = await prepare(`/accounts/${roth.id}`);
		heading('Brokerage');
		await expectComplete(show, () => {
			heading('Roth');
			expectAmount(textOf(rowOf(table('Holdings'), 'VTI')), '7');
			expect(table('History')).toHaveTextContent(/Rollover|Dividend/);
			expect(textOf(document.body)).not.toMatch(/Brokerage|42\.1|First buy|Second buy|Statement/);
		});
	});

	it('starts the edit page from the other account too', async () => {
		const { brokerage, roth } = addAccounts();
		await open(`/accounts/${brokerage.id}/edit`);
		await type(await findField('Name'), '');
		await press('Save changes');
		await waitFor(() => expect(field('Name')).toHaveAttribute('aria-invalid', 'true'));

		await open(`/accounts/${roth.id}/edit`);
		await settle();

		linkAbove('Roth');
		expect(field('Name')).toHaveValue('Roth');
		expect(field('Name')).not.toHaveAttribute('aria-invalid', 'true');
		expect(field('Bank (optional)')).toHaveDisplayValue('Fidelity');
	});
});
