import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	banks,
	choose,
	field,
	noField,
	optionsOf,
	pathTo,
	press,
	settle,
	statusText,
	textOf,
	type
} from '../accounts/testing/harness';
import { reasonOf, TAKEN } from './testing/fake-banks';
import {
	ADD,
	addAs,
	addBanks,
	alertsIn,
	amountsIn,
	as,
	askedFor,
	bankIn,
	bringInForm,
	CHOICES,
	choices,
	chosen,
	decide,
	entered,
	expectReason,
	HERE,
	KIND,
	LEAVE,
	linkTo,
	MORE,
	openBanks,
	openFolded,
	OWED,
	pathOf,
	PATIENCE,
	picker,
	placeOf,
	section,
	show,
	SINCE,
	submit,
	TWO_BANKS,
	unfold,
	VANGUARD,
	WHICH
} from './testing/helpers';

/** 90 days before December 24, which is today in New York but not in UTC any more. */
const NINETY_DAYS_AGO = '2026-09-25';

const bringIn = (connection = TWO_BANKS) => press('Bring in', bringInForm(connection));
const button = (connection = TWO_BANKS) =>
	within(bringInForm(connection)).getByRole('button', { name: 'Bring in' });

/** That the last press sent nothing, and that there is still something to choose. */
async function expectNothingSent(): Promise<void> {
	await settle();
	expect(backend.sent).toEqual([]);
}

describe('accounts that were left out on purpose', () => {
	const more = (connection: string) =>
		within(section(connection)).queryAllByRole('button', { name: MORE }).map(textOf);
	const forms = () => screen.queryAllByRole('form', { name: 'Accounts to bring in' });

	it('are behind a button, and again after a second thought', async () => {
		addBanks();
		await openFolded();
		expect(forms()).toEqual([]);
		expect(more(TWO_BANKS)).toEqual(['Bring in 2 more accounts']);

		await press('Bring in 2 more accounts', section(TWO_BANKS));
		await settle();
		expect(forms()).toEqual([bringInForm(TWO_BANKS)]);
		expect(bringInForm(TWO_BANKS)).toHaveFocus();
		expect(more(TWO_BANKS)).toEqual([]);

		await decide('Sapphire', ADD);
		await press('Cancel', bringInForm(TWO_BANKS));
		await settle();
		expect(forms()).toEqual([]);
		expect(within(section(TWO_BANKS)).getByRole('button', { name: MORE })).toHaveFocus();
		await press('Bring in 2 more accounts', section(TWO_BANKS));
		expect(choices(section(TWO_BANKS))).toEqual([LEAVE, LEAVE]);
	});

	it('are in view as long as nothing is in', async () => {
		banks.addConnection([
			banks.accountAt('Citi', 'Double Cash', '5.00'),
			banks.accountAt('Citi', 'Savings', '6.00')
		]);
		await openFolded();
		expect(more('Citi')).toEqual([]);
		expect(within(bringInForm('Citi')).queryByRole('button', { name: 'Cancel' })).toBeNull();

		await addAs('Double Cash', 'Checking');
		await bringIn('Citi');
		await waitFor(() => expect(more('Citi')).toEqual(['Bring in 1 more account']));
		expect(forms()).toEqual([]);
	});

	it("stay in view when one of them couldn't come in", async () => {
		const { listed } = addBanks();
		listed.joint.problem = { message: 'Its balance is no number.', url: null };
		await openFolded();
		expect(forms()).toEqual([bringInForm(TWO_BANKS)]);
		expect(alertsIn(bringInForm(TWO_BANKS)).map(textOf)).toEqual(['Its balance is no number.']);
		expect(more(VANGUARD)).toEqual(['Bring in 2 more accounts']);
	});

	it('stay in view while one is filled in and another one comes in elsewhere', async () => {
		const [cash, savings] = [
			banks.accountAt('Citi', 'Double Cash', '5.00'),
			banks.accountAt('Citi', 'Savings', '6.00')
		];
		const connection = banks.addConnection([cash, savings]);
		await openFolded();
		const place = await decide('Savings', ADD);
		await type(field('Name', place), 'Holidays');
		cash.account = backend.addAccount({ name: 'Double Cash', bank: 'Citi' });
		banks.syncByItself(connection);
		show(true); // looks again
		await waitFor(() => expect(choices()).toEqual([ADD]));
		await settle();
		expect(field('Name', placeOf(picker('Savings')))).toHaveValue('Holidays');
	});
});

describe('a bank of which nothing is in', () => {
	const isMain = (name: string) =>
		within(section(name)).getByRole('button', { name: 'Sync' }).dataset.variant === 'primary';

	it('says so, and leads to bringing something in before syncing', async () => {
		banks.nextSync = '2026-12-25T11:30:00Z';
		banks.addConnection([banks.accountAt('Citi', 'Double Cash', '5.00')]);
		await openFolded();
		expect(section('Citi')).toHaveTextContent('Nothing brought in yet');
		expect(section('Citi')).not.toHaveTextContent(/Not synced|Next at/);
		expect(isMain('Citi')).toBe(false);

		await addAs('Double Cash', 'Checking');
		await bringIn('Citi');
		await waitFor(() => expect(section('Citi')).toHaveTextContent(/Synced .* Next at/));
		await settle();
		expect(section('Citi')).not.toHaveTextContent('Nothing brought in yet');
		expect(isMain('Citi')).toBe(true);
	});
});

describe('accounts that are left out', () => {
	it('stay left out until someone chooses something else', async () => {
		addBanks();
		await openBanks();

		for (const name of ['Sapphire', 'Joint', 'Roth IRA', 'Trust']) {
			expect(optionsOf(picker(name))).toEqual(CHOICES);
			expect(chosen(picker(name)), name).toBe(LEAVE);
		}
		expect(choices()).toHaveLength(4);
		for (const connection of [TWO_BANKS, VANGUARD]) {
			expect(field(SINCE, bringInForm(connection))).toHaveValue(NINETY_DAYS_AGO);
			expect(button(connection)).toBeDisabled();
			await submit(bringInForm(connection));
		}
		await expectNothingSent();
	});

	it('have their balance with them, as the bank says it', async () => {
		addBanks();
		await openBanks();

		expect(amountsIn(textOf(placeOf(picker('Sapphire'))))).toEqual(['450.25']);
		expect(amountsIn(textOf(placeOf(picker('Joint'))))).toEqual(['77.05']);
		expect(amountsIn(textOf(placeOf(picker('Trust'))))).toEqual(['-20.75']);
	});

	it('are left out again after a second thought', async () => {
		const { twoBanks, listed } = addBanks();
		await openBanks();
		await addAs('Joint', 'Checking');
		expect(button()).toBeEnabled();
		expect(button(VANGUARD)).toBeDisabled();
		await decide('Joint', LEAVE);
		expect(button()).toBeDisabled();

		await addAs('Joint', 'Checking');
		await addAs('Sapphire', 'Checking');
		await decide('Sapphire', LEAVE);
		await bringIn();
		await waitFor(() => expect(backend.saved).toHaveLength(1));

		expect(askedFor()).toEqual({
			path: pathOf(twoBanks, 'accounts'),
			since: NINETY_DAYS_AGO,
			accounts: [as(listed.joint, { new: { name: 'Joint', bank: 'Ally Bank', kind: 'checking' } })]
		});
	});

	it('have only a reason if they can never be brought in', async () => {
		const { twoBanks } = addBanks();
		const reason = "Its currency has no code, so it can't be brought in.";
		const problem = { message: reason, url: null };
		const points = { asset: 'https://bank.example/points', problem };
		twoBanks.accounts.push(banks.accountAt('Chase', 'Rewards', '120.00', points));
		await openBanks();

		expect(section(TWO_BANKS)).toHaveTextContent('Rewards');
		expect(alertsIn(section(TWO_BANKS)).map(textOf).join()).toContain(reason);
		expect(screen.queryByRole('combobox', { name: /Rewards/ })).toBeNull();
		expect(choices(section(TWO_BANKS))).toEqual([LEAVE, LEAVE]);
	});

	it('have only a reason without a readable balance, until the bank gives one', async () => {
		const { listed } = addBanks();
		const problem = { message: 'Its balance is no number.', url: null };
		Object.assign(listed.joint, { problem, isUnreadable: true });
		await openBanks();

		const alert = alertsIn(section(TWO_BANKS)).find((one) => textOf(one).includes(problem.message));
		expect(alert).toBeDefined();
		const place = alert!.closest<HTMLElement>('li, [role="group"], tr') ?? alert!.parentElement!;
		expect(textOf(place)).toContain('Joint');
		expect(textOf(place)).not.toMatch(/\d|null|undefined|invalid|NaN|USD/i);
		expect(screen.queryByRole('combobox', { name: /Joint/ })).toBeNull();
		expect(choices(section(TWO_BANKS)), 'the others can be').toEqual([LEAVE]);

		const fixed = { problem: null, isUnreadable: false };
		banks.next = {
			...{ added: 0, moves: 0, balances: 0 },
			change: () => Object.assign(listed.joint, fixed)
		};
		await press('Sync', section(TWO_BANKS));
		await waitFor(() => expect(alertsIn(document.body)).toEqual([]));
		await settle();
		await unfold();
		expect(chosen(picker('Joint'))).toBe(LEAVE);
		expect(amountsIn(textOf(placeOf(picker('Joint'))))).toEqual(['77.05']);
	});

	it('leave a new one out that turns up in a sync, and move no choice to it', async () => {
		const { twoBanks } = addBanks();
		await openBanks();
		await decide('Sapphire', ADD);
		banks.next = {
			...{ added: 0, moves: 0, balances: 0 },
			change: ({ accounts }) => accounts.unshift(banks.accountAt('Chase', 'Brand new', '5.00'))
		};
		await press('Sync', section(TWO_BANKS));

		await waitFor(() => picker('Brand new'));
		await settle();
		expect(chosen(picker('Brand new'))).toBe(LEAVE);
		expect(chosen(picker('Joint'))).toBe(LEAVE);
		expect(twoBanks.accounts.filter(({ account }) => account)).toHaveLength(2);
		expect(backend.sent).toHaveLength(1);
	});
});

describe('"Add it"', () => {
	it('is filled in from the bank, except for what it is', async () => {
		addBanks();
		await openBanks();
		const place = await decide('Joint', ADD);

		expect(field('Name', place)).toHaveValue('Joint');
		expect(bankIn(place)).toBe('Ally Bank');
		expect(chosen(field(KIND, place))).toBe('Choose…');
		expect(optionsOf(field(KIND, place))).toEqual([
			'Choose…',
			'Checking',
			'Savings',
			'Credit card',
			'Loan',
			'Investments',
			'Something else'
		]);
		expect(noField(WHICH, place)).toBe(true);
	});

	it.each([
		{ what: 'has none yet', other: null },
		{ what: 'has only others', other: 'Mercury' }
	])('knows a bank that is new when the books $what', async ({ other }) => {
		backend.addDollar();
		backend.addAccount({ name: 'Everyday', bank: other });
		const card = banks.accountAt('Citi', 'Double Cash', '-5.00');
		const connection = banks.addConnection([card, banks.accountAt('Citi', 'Other', '1.00')]);
		await openBanks();
		const place = await addAs('Double Cash', 'Credit card');
		expect(bankIn(place)).toBe('Citi');

		await bringIn('Citi');
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		expect(askedFor()).toEqual({
			path: pathOf(connection, 'accounts'),
			since: NINETY_DAYS_AGO,
			accounts: [as(card, { new: { name: 'Double Cash', bank: 'Citi', kind: 'credit_card' } })]
		});
	});

	it.each([
		{ given: 'Everyday Checking (4821)', name: 'Everyday Checking', last4: '4821' },
		{ given: 'Freedom Card®(4821)', name: 'Freedom Card', last4: '4821' },
		{ given: 'Total Checking™ \uFFFD\uFFFD', name: 'Total Checking', last4: '' },
		{ given: 'Savings (482)', name: 'Savings (482)', last4: '' },
		{ given: 'Savings (48213)', name: 'Savings (48213)', last4: '' },
		{ given: '(4821) Savings', name: '(4821) Savings', last4: '' },
		{ given: '(4821)', name: '(4821)', last4: '' }
	])('makes of $given what a person would', async ({ given, name, last4 }) => {
		backend.addDollar();
		const checking = banks.accountAt('Citi™', given, '5.00');
		banks.addConnection([checking]);
		await openBanks();
		const place = await addAs(given, 'Checking');

		expect(field('Name', place)).toHaveValue(name);
		expect(field('Last 4 digits (optional)', place)).toHaveValue(last4);
		expect(bankIn(place)).toBe('Citi');

		await bringIn('Citi™');
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		const digits = last4 ? { last4 } : {};
		expect(askedFor().accounts).toEqual([
			as(checking, { new: { name, bank: 'Citi', kind: 'checking', ...digits } })
		]);
	});

	it('keeps the digits in a name that another account of the bank has too', async () => {
		backend.addDollar();
		const [first, second] = [
			banks.accountAt('Citi', 'Checking (1111)', '5.00'),
			banks.accountAt('Citi', 'Checking (2222)', '6.00')
		];
		const elsewhere = banks.accountAt('Ally Bank', 'Checking (3333)', '7.00');
		banks.addConnection([first, second, elsewhere]);
		await openBanks();
		for (const name of ['Checking (1111)', 'Checking (2222)', 'Checking (3333)']) {
			await addAs(name, 'Checking');
		}
		await bringIn('Citi, Ally Bank');
		await waitFor(() => expect(backend.saved).toHaveLength(1));

		const kind = 'checking';
		expect(askedFor().accounts).toEqual([
			as(first, { new: { name: 'Checking (1111)', bank: 'Citi', kind } }),
			as(second, { new: { name: 'Checking (2222)', bank: 'Citi', kind } }),
			as(elsewhere, { new: { name: 'Checking', bank: 'Ally Bank', kind, last4: '3333' } })
		]);
	});

	it('brings in what was chosen and typed, and says what came with it', async () => {
		const { twoBanks, listed } = addBanks();
		await openBanks();
		const place = await addAs('Joint', 'Savings');
		await type(field('Name', place), 'House fund');
		await type(field(SINCE, bringInForm(TWO_BANKS)), '2026-11-01');
		banks.next = { added: 12, moves: 2, balances: 3 };
		await bringIn();

		await waitFor(() => expect(statusText()).toContain('12 new transactions, 2 moves, 3 balances'));
		expect(askedFor()).toEqual({
			path: pathOf(twoBanks, 'accounts'),
			since: '2026-11-01',
			accounts: [
				as(listed.joint, { new: { name: 'House fund', bank: 'Ally Bank', kind: 'savings' } })
			]
		});
		const link = linkTo(pathTo('Assets:Ally Bank:House fund'), section(TWO_BANKS));
		expect(amountsIn(textOf(placeOf(link)))).toEqual(['77.05']);
		expect(screen.queryByRole('combobox', { name: 'Joint' })).toBeNull();
	});

	it('leaves the others out afterwards, whatever was chosen before', async () => {
		addBanks();
		await openBanks();
		await addAs('Sapphire', 'Checking'); // the first of two, so the second takes its place
		await bringIn();
		await waitFor(() => linkTo(pathTo('Assets:Chase:Sapphire')));
		await settle();

		expect(screen.queryByRole('combobox', { name: 'Joint' })).toBeNull();
		await press('Bring in 1 more account', section(TWO_BANKS));
		expect(chosen(picker('Joint'))).toBe(LEAVE);
		expect(noField(KIND)).toBe(true);
		expect(button()).toBeDisabled();
		await submit(bringInForm(TWO_BANKS));
		await settle();
		expect(backend.sent).toHaveLength(1);
	});

	it('has to be told what it is', async () => {
		addBanks();
		await openBanks();
		await addAs('Sapphire', 'Checking');
		await decide('Joint', ADD);
		await bringIn();

		await waitFor(() =>
			expect(field(KIND, placeOf(picker('Joint')))).toHaveAttribute('aria-invalid', 'true')
		);
		expect(field(KIND, placeOf(picker('Sapphire')))).not.toHaveAttribute('aria-invalid', 'true');
		await expectNothingSent();
	});

	it('can be several at once, each as it was chosen', async () => {
		const { listed } = addBanks();
		await openBanks();
		await addAs('Sapphire', 'Checking');
		await addAs('Joint', 'Savings');
		await type(field('Name', placeOf(picker('Joint'))), 'Ours');
		await bringIn();
		await waitFor(() => expect(backend.saved).toHaveLength(1));

		expect(askedFor().accounts).toHaveLength(2);
		expect(askedFor().accounts).toEqual(
			expect.arrayContaining([
				as(listed.sapphire, { new: { name: 'Sapphire', bank: 'Chase', kind: 'checking' } }),
				as(listed.joint, { new: { name: 'Ours', bank: 'Ally Bank', kind: 'savings' } })
			])
		);
	});

	it('goes to the connection it belongs to, and to no other', async () => {
		const { vanguard, listed } = addBanks();
		await openBanks();
		await addAs('Joint', 'Savings');
		await addAs('Roth IRA', 'Investments');
		await bringIn(VANGUARD);
		await waitFor(() => linkTo(pathTo('Assets:Vanguard:Roth IRA'), section(VANGUARD)));
		await settle();

		expect(askedFor()).toEqual({
			path: pathOf(vanguard, 'accounts'),
			since: NINETY_DAYS_AGO,
			accounts: [
				as(listed.roth, { new: { name: 'Roth IRA', bank: 'Vanguard', kind: 'investments' } })
			]
		});
		expect(backend.sent).toHaveLength(1);
		picker('Joint', section(TWO_BANKS));
	});

	it('stays out when its first sync has a problem, and says why', async () => {
		addBanks();
		await openBanks();
		await addAs('Joint', 'Savings');
		const problem = { message: 'Ally Bank is being repaired.', url: null };
		banks.next = {
			...{ added: 0, moves: 0, balances: 0 },
			change: ({ accounts }) => Object.assign(accounts[3]!, { problem })
		};
		await bringIn();

		await waitFor(() => expect(alertsIn(document.body)).toHaveLength(1));
		await settle();
		expect(
			alertsIn(placeOf(picker('Joint')))
				.map(textOf)
				.join()
		).toContain(problem.message);
		expect(backend.accounts.map(({ name }) => name)).not.toContain('Joint');
	});
});

describe('"It\'s already here"', () => {
	it('offers the open accounts that no bank keeps', async () => {
		addBanks();
		await openBanks();
		const place = await decide('Joint', HERE);
		const which = field(WHICH, place);

		expect(chosen(which)).toBe('Choose…');
		const [first, ...others] = optionsOf(which);
		expect(first).toBe('Choose…');
		expect(others.toSorted()).toEqual([
			expect.stringContaining('Visa'),
			expect.stringContaining('Wallet')
		]);
		expect(noField('Name', place)).toBe(true);
		expect(noField(KIND, place)).toBe(true);
	});

	it('brings in nothing until one is chosen, and then continues with that one', async () => {
		const { twoBanks, listed, books } = addBanks();
		await openBanks();
		const place = await decide('Joint', HERE);
		await bringIn();
		await expectNothingSent();
		expect(chosen(picker('Joint'))).toBe(HERE);

		await choose(field(WHICH, place), 'Wallet');
		await bringIn();
		await waitFor(() => linkTo(pathTo(books.wallet), section(TWO_BANKS)));
		expect(askedFor()).toEqual({
			path: pathOf(twoBanks, 'accounts'),
			since: NINETY_DAYS_AGO,
			accounts: [as(listed.joint, { account: books.wallet.id })]
		});
		expect(backend.accounts).toHaveLength(6);
	});

	it('sends nothing about a new account that was filled in before', async () => {
		const { listed, books } = addBanks();
		await openBanks();
		await addAs('Joint', 'Loan');
		const place = await decide('Joint', HERE);
		await choose(field(WHICH, place), 'Wallet');
		await bringIn();
		await waitFor(() => expect(backend.saved).toHaveLength(1));

		expect(askedFor().accounts).toEqual([as(listed.joint, { account: books.wallet.id })]);
	});
});

describe('"Is this what you owe?"', () => {
	const ANSWERS = [
		{ answer: 'Yes', owed: true },
		{ answer: 'No', owed: false }
	];
	const KINDS = [
		{ kind: 'Credit card', sent: 'credit_card' },
		{ kind: 'Loan', sent: 'loan' }
	];

	it.each(KINDS.flatMap((kind) => ANSWERS.map((answer) => ({ ...kind, ...answer }))))(
		'is asked about a new $kind, and "$answer" is sent',
		async ({ kind, sent, answer, owed }) => {
			const { listed } = addBanks();
			await openBanks();
			const place = await addAs('Sapphire', kind);
			const question = field(OWED, place);
			expect(optionsOf(question)).toEqual(['Choose…', 'Yes', 'No']);
			expect(chosen(question)).toBe('Choose…');

			await bringIn();
			await expectNothingSent();

			await choose(field(OWED, placeOf(picker('Sapphire'))), answer);
			await bringIn();
			await waitFor(() => expect(backend.saved).toHaveLength(1));
			expect(askedFor().accounts).toEqual([
				as(listed.sapphire, { owed, new: { name: 'Sapphire', bank: 'Chase', kind: sent } })
			]);
		}
	);

	it.each(ANSWERS)('is asked about a card that is here, and "$answer" is sent', async (one) => {
		const { listed, books } = addBanks();
		await openBanks();
		const place = await decide('Sapphire', HERE);
		expect(noField(OWED, place)).toBe(true);
		await choose(field(WHICH, place), books.visa.name);
		await settle();
		expect(chosen(field(OWED, placeOf(picker('Sapphire'))))).toBe('Choose…');

		await bringIn();
		await expectNothingSent();

		await choose(field(OWED, placeOf(picker('Sapphire'))), one.answer);
		await bringIn();
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		expect(askedFor().accounts).toEqual([
			as(listed.sapphire, { owed: one.owed, account: books.visa.id })
		]);
	});

	it.each([
		{ what: 'a debt that is negative', name: 'Negative', kind: 'Credit card' },
		{ what: 'a card with nothing on it', name: 'Zero', kind: 'Credit card' },
		{ what: 'an account that is no debt', name: 'Positive', kind: 'Checking' }
	])('is not asked about $what', async ({ name, kind }) => {
		banks.addConnection([
			banks.accountAt('Chase', 'Negative', '-450.25'),
			banks.accountAt('Chase', 'Zero', '0'),
			banks.accountAt('Chase', 'Positive', '450.25')
		]);
		await openBanks();
		await addAs(name, kind);
		await settle();

		expect(noField(OWED)).toBe(true);
		await bringIn('Chase');
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		expect(askedFor().accounts).toEqual([expect.not.objectContaining({ owed: true })]);
	});

	it('is forgotten when the account turns out to be no debt', async () => {
		addBanks();
		await openBanks();
		const place = await addAs('Sapphire', 'Credit card');
		await choose(field(OWED, place), 'Yes');
		await choose(field(KIND, placeOf(picker('Sapphire'))), 'Checking');
		await settle();
		expect(noField(OWED)).toBe(true);

		await bringIn();
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		expect(askedFor().accounts).toEqual([expect.not.objectContaining({ owed: true })]);
	});

	it('is asked for each account on its own', async () => {
		const { listed } = addBanks();
		await openBanks();
		await addAs('Sapphire', 'Credit card');
		await addAs('Joint', 'Loan');
		await choose(field(OWED, placeOf(picker('Sapphire'))), 'Yes');
		expect(chosen(field(OWED, placeOf(picker('Joint'))))).toBe('Choose…');
		await bringIn();
		await expectNothingSent();

		await choose(field(OWED, placeOf(picker('Joint'))), 'No');
		await bringIn();
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		expect(askedFor().accounts).toEqual(
			expect.arrayContaining([
				expect.objectContaining({ id: listed.sapphire.id, owed: true }),
				expect.objectContaining({ id: listed.joint.id, owed: false })
			])
		);
	});
});

describe('two accounts of the same name', () => {
	it('have their bank with them when they are left out', async () => {
		const chase = banks.accountAt('Chase', 'Checking', '10.01');
		const ally = banks.accountAt('Ally Bank', 'Checking', '20.02');
		banks.addConnection([chase, ally, banks.accountAt('Chase', 'Savings', '30.03')]);
		await openBanks();

		const [first, second] = [/Checking.*Chase|Chase.*Checking/, /Checking.*Ally|Ally.*Checking/];
		expect(amountsIn(textOf(placeOf(picker(first))))).toEqual(['10.01']);
		expect(amountsIn(textOf(placeOf(picker(second))))).toEqual(['20.02']);
		await addAs(second, 'Checking');
		expect(field('Name', placeOf(picker(second)))).toHaveValue('Checking');
		await bringIn(TWO_BANKS);
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		expect(askedFor().accounts).toEqual([
			as(ally, { new: { name: 'Checking', bank: 'Ally Bank', kind: 'checking' } })
		]);
	});

	it('have their bank with them in the choice of accounts that are here', async () => {
		const { listed } = addBanks();
		backend.addAccount({ name: 'Checking', bank: 'Mercury' });
		const citi = backend.addAccount({ name: 'Checking', bank: 'Citi' });
		await openBanks();
		const which = field(WHICH, await decide('Joint', HERE));
		const same = optionsOf(which).filter((option) => option.includes('Checking'));
		expect(same).toHaveLength(2);
		expect(same.join()).toMatch(/Mercury/);

		await choose(
			which,
			same.find((option) => option.includes('Citi'))!
		);
		await bringIn();
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		expect(askedFor().accounts).toEqual([as(listed.joint, { account: citi.id })]);
	});
});

describe('bringing in', () => {
	/** Chooses something different for each account of a connection. */
	async function fillIn(): Promise<void> {
		await addAs('Sapphire', 'Credit card');
		const place = placeOf(picker('Sapphire'));
		await type(field('Name', place), 'Travel card');
		await choose(field(OWED, place), 'Yes');
		await choose(field(WHICH, await decide('Joint', HERE)), 'Wallet');
		await decide('Trust', ADD); // of the other connection
		await type(field(SINCE, bringInForm(TWO_BANKS)), '2026-10-31');
		await settle();
	}

	const FAILURES: {
		what: string;
		reason: string;
		start: () => void;
		stop: () => void;
		/** Any other reason shows at once. */
		patience?: typeof PATIENCE;
	}[] = [
		...(['another sync is running', 'there were too many', 'SimpleFIN is silent'] as const).map(
			(what) => ({
				what,
				reason: reasonOf(what),
				start: () => (banks.obstacle = what),
				stop: () => (banks.obstacle = null)
			})
		),
		{
			what: 'an account was brought in elsewhere',
			reason: TAKEN,
			start: () => backend.failNext('POST', /\/accounts$/, TAKEN, 409),
			stop: () => {}
		},
		{
			what: 'the books have a problem',
			reason: 'This transaction is unbalanced.',
			start: () => (backend.problem = 'This transaction is unbalanced.'),
			stop: () => (backend.problem = null)
		},
		{
			what: "the app can't be reached",
			reason: "Couldn't reach the app",
			start: () => (backend.offline = true),
			stop: () => (backend.offline = false),
			patience: PATIENCE
		}
	];

	it.each(FAILURES)('keeps everything when $what, to send again', PATIENCE, async (failure) => {
		const { listed, books } = addBanks();
		await openBanks();
		await fillIn();
		const before = entered();
		const [chosenBefore, countBefore] = [choices(), backend.accounts.length];
		failure.start();
		await bringIn();

		await expectReason(() => bringInForm(TWO_BANKS), failure.reason, failure.patience);
		await settle();
		expect(entered()).toEqual(before);
		expect(choices()).toEqual(chosenBefore);
		expect(backend.accounts).toHaveLength(countBefore);
		expect(alertsIn(section(VANGUARD))).toEqual([]);
		expect(statusText()).toBe('');

		failure.stop();
		await bringIn();
		await waitFor(() => linkTo(pathTo('Liabilities:Chase:Travel card')));
		await settle();
		const wanted = {
			since: '2026-10-31',
			accounts: expect.arrayContaining([
				as(listed.sapphire, {
					owed: true,
					new: { name: 'Travel card', bank: 'Chase', kind: 'credit_card' }
				}),
				as(listed.joint, { account: books.wallet.id })
			]) as unknown
		};
		expect(askedFor()).toEqual(expect.objectContaining(wanted));
		expect(document.body).not.toHaveTextContent(failure.reason);
	});

	it('is sent once, however often the button is pressed', async () => {
		addBanks();
		await openBanks();
		await addAs('Joint', 'Savings');
		const release = backend.hold('POST', /\/accounts$/);
		await bringIn();
		await submit(bringInForm(TWO_BANKS));
		await submit(bringInForm(TWO_BANKS));
		await new Promise((resolve) => setTimeout(resolve, 20));
		expect(backend.sent).toHaveLength(1);

		release();
		await waitFor(() => linkTo(pathTo('Assets:Ally Bank:Joint')));
		await settle();
		expect(backend.sent).toHaveLength(1);
	});

	it('needs a date', async () => {
		addBanks();
		await openBanks();
		await addAs('Joint', 'Savings');
		await type(field(SINCE, bringInForm(TWO_BANKS)), '');
		await submit(bringInForm(TWO_BANKS));
		await settle();

		expect(backend.saved).toEqual([]);
		expect(chosen(picker('Joint'))).toBe(ADD);
		expect(chosen(field(KIND, placeOf(picker('Joint'))))).toBe('Savings');
	});

	it('says so when the page fails to refresh, and brings nothing in twice', async () => {
		addBanks();
		await openBanks();
		await addAs('Joint', 'Savings');
		backend.offlineAfterSave = true;
		await bringIn();

		await waitFor(() => expect(statusText()).toMatch(/couldn't refresh/i));
		expect(alertsIn(document.body)).toEqual([]);
		for (const again of screen.queryAllByRole('button', { name: 'Bring in' })) {
			expect(again).toBeDisabled();
		}

		backend.offline = backend.offlineAfterSave = false;
		await press('Try again');
		await waitFor(() => expect(statusText()).not.toMatch(/couldn't refresh/i));
		linkTo(pathTo('Assets:Ally Bank:Joint'));
		await unfold();
		expect(chosen(picker('Sapphire'))).toBe(LEAVE);
		expect(backend.sent).toHaveLength(1);
	});
});
