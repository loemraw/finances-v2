import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	address,
	backend,
	choose,
	destinations,
	expectAmount,
	field,
	findAlert,
	findField,
	kindPicker,
	linkAbove,
	open,
	openMainForm,
	pathTo,
	prepare,
	press,
	rowOf,
	settle,
	statusText,
	submitOf,
	textOf,
	type
} from './testing/harness';

/** Leaving a page while it waits for an answer, which must change nothing about where one went. */

const DEC_15 = '2026-12-15';
const BROKERAGE = '/accounts/Assets%3AVanguard%3ABrokerage';
const ROTH = '/accounts/Assets%3AFidelity%3ARoth';

/** Two accounts that hold the same thing, so that one can be mistaken for the other. */
function addAccounts(): void {
	const dollar = backend.addDollar();
	const add = (name: string, bank: string, quantity: string) =>
		pathTo(backend.addAccount({ name, bank }, [[dollar, [DEC_15, quantity]]]));
	const paths = [add('Brokerage', 'Vanguard', '1850.75'), add('Roth', 'Fidelity', '12.5')];
	expect(paths).toEqual([BROKERAGE, ROTH]);
}

const heading = (name: string) => screen.getByRole('heading', { level: 1, name });

/** The pages to go to, and what each shows. */
const SHOWS: Record<string, () => void> = {
	'/accounts': () => {
		heading('Accounts');
		expect(screen.getByRole('table', { name: 'Accounts' })).toHaveTextContent('Roth');
	},
	[BROKERAGE]: () => heading('Brokerage'),
	[`${BROKERAGE}/edit`]: () => {
		heading('Edit account');
		linkAbove('Brokerage');
	},
	[ROTH]: () => {
		heading('Roth');
		linkAbove('All accounts');
		const holdings = screen.getByRole('table', { name: 'Holdings' });
		expectAmount(textOf(rowOf(holdings, 'USD')), '12.5');
		expect(document.body).not.toHaveTextContent(/Brokerage|Vanguard|1,850\.75|1234/);
	},
	[`${ROTH}/edit`]: () => {
		heading('Edit account');
		linkAbove('Roth');
		expect(field('Name')).toHaveValue('Roth');
		expect(field('Bank (optional)')).toHaveDisplayValue('Fidelity');
	}
};

/** That a page is shown as it would be if nothing had been waiting for an answer. */
function expectShown(path: string): void {
	expect(address()).toBe(path);
	SHOWS[path]!();
	expect(screen.queryByRole('alert')).toBeNull();
	expect(statusText().trim()).toBe('');
	for (const button of screen.queryAllByRole('button')) expect(button).toBeEnabled();
}

const TIMES = ['before the next page has loaded', 'after the next page has loaded'] as const;

/** Goes to an address, and lets what is being waited for be answered before or after that. */
async function leave(
	path: string,
	time: (typeof TIMES)[number],
	answer: () => Promise<void>
): Promise<void> {
	if (time === 'after the next page has loaded') {
		await open(path);
		await answer();
	} else {
		const from = address();
		const release = backend.hold('GET', /./);
		const loading = prepare(path);
		await settle();
		await answer();
		expect(address()).toBe(from);
		release();
		await (
			await loading
		)();
	}
	await settle();
}

interface Save {
	button: string;
	from: string;
	fill: () => Promise<void>;
	method: string;
	path: RegExp;
	/** Where to go meanwhile: everywhere but where the save itself would lead. */
	to: string[];
}

const SAVES: Save[] = [
	{
		button: 'Add account',
		from: '/accounts/new',
		fill: async () => {
			await type(await findField('Name'), 'Everyday');
			await choose(kindPicker()!, 'Checking');
		},
		method: 'POST',
		path: /\/accounts$/,
		to: ['/accounts', ROTH]
	},
	{
		button: 'Save changes',
		from: `${BROKERAGE}/edit`,
		fill: async () => type(await findField('Last 4 digits (optional)'), '9014'),
		method: 'PATCH',
		path: /\/account\?id=Assets:Vanguard:Brokerage$/,
		to: ['/accounts', ROTH, `${ROTH}/edit`]
	},
	{
		button: 'Archive account',
		from: `${BROKERAGE}/edit`,
		fill: async () => {},
		method: 'PATCH',
		path: /\/account\?id=Assets:Vanguard:Brokerage$/,
		to: [BROKERAGE, ROTH, `${ROTH}/edit`]
	},
	{
		button: 'Save',
		from: BROKERAGE,
		fill: async () => {
			await press('Update USD');
			await type(await findField('Quantity'), '1234');
		},
		method: 'POST',
		path: /\/updates\?/,
		to: ['/accounts', `${BROKERAGE}/edit`, ROTH]
	}
];

describe('going somewhere else while a save is running', () => {
	/** Presses the button, and returns what has the save carried out and answered. */
	async function start(save: Pick<Save, 'button' | 'method' | 'path'>) {
		const release = backend.hold(save.method, save.path);
		await press(save.button);
		await waitFor(() => expect(backend.sent.at(-1)?.path).toMatch(save.path));
		await settle();
		return async () => {
			release();
			await waitFor(() => expect(backend.saved.at(-1)?.path).toMatch(save.path));
			await settle();
		};
	}

	const cases = SAVES.flatMap((save) =>
		save.to.flatMap((to) => TIMES.map((time) => ({ ...save, to, time })))
	);

	it.each(cases)('stays on $to when $button is answered $time', async ({ to, time, ...save }) => {
		addAccounts();
		await open(save.from);
		await save.fill();
		const answer = await start(save);

		await leave(to, time, answer);

		expect(destinations.filter((destination) => destination !== to)).toEqual([]);
		expectShown(to);
		expect(backend.sent).toHaveLength(1);
	});

	it.each(TIMES)('goes on from choosing the main asset when it is answered %s', async (time) => {
		addAccounts();
		backend.main = null;
		await open('/accounts');
		const form = await openMainForm();
		await choose(within(form).getByRole('combobox'), 'US Dollar (USD)');
		const button = submitOf(form).textContent!.trim();
		const answer = await start({ button, method: 'PUT', path: /book\/main$/ });

		await leave(ROTH, time, answer);

		expect(destinations.filter((destination) => destination !== ROTH)).toEqual([]);
		expectShown(ROTH);
	});
});

describe('going to another account after "Try again"', () => {
	const PAGES = [
		{ from: BROKERAGE, to: ROTH },
		{ from: `${BROKERAGE}/edit`, to: `${ROTH}/edit` }
	];
	const cases = PAGES.flatMap((page) =>
		TIMES.flatMap((time) =>
			[true, false].map((exists) => ({
				...page,
				time,
				exists,
				what: exists ? 'the first account' : 'that the first account does not exist'
			}))
		)
	);

	it.each(cases)(
		'shows only $to when the answer is $what, $time',
		async ({ from, to, time, exists }) => {
			addAccounts();
			backend.offline = true;
			await open(from);
			await findAlert("Couldn't reach the app");
			backend.offline = false;
			if (!exists) backend.accounts = backend.accounts.filter(({ name }) => name !== 'Brokerage');

			const asked = backend.reads.length;
			const release = backend.hold('GET', /./);
			await press('Try again');
			await waitFor(() => expect(backend.reads.length).toBeGreaterThan(asked));
			await settle();
			backend.holdNoMore();
			await leave(to, time, async () => {
				release();
				await settle();
			});

			expectShown(to);
			expect(document.body).not.toHaveTextContent('Account not found');
		}
	);
});
