import { screen, waitFor, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it } from 'vitest';
import {
	address,
	backend,
	banks,
	expectLeadsTo,
	field,
	findAlert,
	open,
	press,
	settle,
	statusText,
	textOf
} from '../accounts/testing/harness';
import { NOT_A_TOKEN, reasonOf, tokenFor, USED } from './testing/fake-banks';
import {
	addBanks,
	alertsIn,
	amountsIn,
	choices,
	connectForm,
	expectNowhere,
	expectReason,
	LEAVE,
	openBanks,
	picker,
	placeOf,
	section,
	submit,
	TWO_BANKS,
	typeToken,
	VANGUARD
} from './testing/helpers';

const TOKEN = tokenFor('https://bridge.example/simplefin/claim/MADE-UP-ONE');
const OTHER = tokenFor('https://bridge.example/simplefin/claim/MADE-UP-TWO');
const UNREACHABLE = "Couldn't reach the app";

const connecting = (token: string) => ({
	method: 'POST',
	path: '/api/connections/simplefin',
	body: { token }
});

/** The names of the banks behind the token, once they are connected. */
const NEW = 'Ally Bank, Citi';

beforeEach(() => {
	banks.tokens.add(TOKEN);
	banks.listed = [
		banks.accountAt('Ally Bank', 'Online Savings', '8000.10'),
		banks.accountAt('Citi', 'Double Cash', '-1850.75')
	];
});

describe('the way to the banks', () => {
	it('is a link on the accounts page, also before there is any account', async () => {
		await open('/accounts');
		expectLeadsTo(await screen.findByRole('link', { name: 'Banks' }), '/banks');
	});

	it('is a link on the accounts page next to the accounts', async () => {
		addBanks();
		await open('/accounts');
		expectLeadsTo(await screen.findByRole('link', { name: 'Banks' }), '/banks');
	});
});

describe('connecting', () => {
	it('starts with both ways, and what each is', async () => {
		await openBanks();
		expect(document.body).toHaveTextContent('No banks connected yet');
		expect(document.body).toHaveTextContent("on Plaid's page");
		expect(document.body).toHaveTextContent('Add your banks at SimpleFIN. It gives you a token');
		expect(screen.queryByRole('form')).toBeNull();
		expect(screen.getAllByRole('button', { name: /^Connect/ })).toHaveLength(2);

		await press('Connect SimpleFIN');
		screen.getByRole('form', { name: 'Connect SimpleFIN' });
		await press('Cancel');
		await waitFor(() =>
			expect(screen.getByRole('button', { name: 'Connect SimpleFIN' })).toHaveFocus()
		);
	});

	it('starts without a bank, and says where to get a token', async () => {
		banks.plaid.ready = false;
		await openBanks();

		expect(document.body).toHaveTextContent('No banks connected yet');
		const form = screen.getByRole('form', { name: 'Connect SimpleFIN' });
		expect(field('Setup token', form)).toHaveValue('');
		const link = within(form).getByRole<HTMLAnchorElement>('link', { name: 'Get a setup token' });
		expect(new URL(link.href).protocol).toBe('https:');
		expect(new URL(link.href).hostname).toMatch(/(^|\.)simplefin\.org$/);
	});

	it('lists what the bank has, and leaves all of it out', async () => {
		await openBanks();
		const form = await connectForm();
		await typeToken(form, TOKEN);
		await press('Connect', form);

		await waitFor(() => section(NEW));
		await settle();
		expect(document.body).not.toHaveTextContent('No banks connected yet');
		expect(section(NEW)).toHaveTextContent('Nothing brought in yet');
		expect(section(NEW)).toHaveTextContent(`${NEW} is connected. Choose what to bring in.`);
		expect(amountsIn(textOf(placeOf(picker('Online Savings'))))).toEqual(['8,000.10']);
		expect(amountsIn(textOf(placeOf(picker('Double Cash'))))).toEqual(['-1,850.75']);
		expect(choices()).toEqual([LEAVE, LEAVE]);
		expect(backend.sent).toEqual([connecting(TOKEN)]);
		expect(backend.accounts).toEqual([]);
	});

	it('says that it is running, and sends the token once', async () => {
		await openBanks();
		const form = await connectForm();
		await typeToken(form, TOKEN);
		const release = backend.hold('POST', /simplefin$/);
		await press('Connect', form);

		await within(form).findByRole('button', { name: 'Connecting…' });
		await submit(form);
		await submit(form);
		await new Promise((resolve) => setTimeout(resolve, 20));
		expect(backend.sent).toEqual([connecting(TOKEN)]);

		release();
		await waitFor(() => section(NEW));
		expect(screen.queryByRole('button', { name: 'Connecting…' })).toBeNull();
		expect(alertsIn(document.body)).toEqual([]);
	});

	it('sends nothing without a token', async () => {
		await openBanks();
		const form = await connectForm();
		await submit(form);
		await settle();

		expect(backend.sent).toEqual([]);
	});

	it('adds to the banks that are connected already, behind a button', async () => {
		addBanks();
		await openBanks();
		expect(screen.queryByRole('form', { name: 'Connect SimpleFIN' })).toBeNull();

		await press('Connect SimpleFIN');
		const form = await screen.findByRole('form', { name: 'Connect SimpleFIN' });
		await typeToken(form, TOKEN);
		await press('Connect', form);

		await waitFor(() => section(NEW));
		section(TWO_BANKS);
		section(VANGUARD);
	});
});

describe('a refused token', () => {
	const REFUSALS: { why: string; token: string; reason: string; arrange?: () => void }[] = [
		{ why: 'was used', token: OTHER, reason: USED },
		{ why: 'is none', token: 'my password', reason: NOT_A_TOKEN },
		{
			why: "isn't https",
			token: tokenFor('http://bridge.example/simplefin/claim/MADE-UP'),
			reason: NOT_A_TOKEN
		},
		{
			why: "can't be exchanged now",
			token: TOKEN,
			reason: reasonOf('SimpleFIN is silent'),
			arrange: () => (banks.obstacle = 'SimpleFIN is silent')
		},
		{
			why: "doesn't reach the app",
			token: TOKEN,
			reason: UNREACHABLE,
			arrange: () => (backend.offline = true)
		}
	];

	it.each(REFUSALS)('stays typed when it $why, and can be sent again', async (refusal) => {
		const { token, reason, arrange } = refusal;
		await openBanks();
		await typeToken(await connectForm(), token);
		arrange?.();
		await press('Connect', await connectForm());

		const form = () => screen.getByRole('form', { name: 'Connect SimpleFIN' });
		await expectReason(form, reason);
		expect(field('Setup token', form())).toHaveValue(token);
		expect(screen.queryAllByRole('region', { name: NEW })).toEqual([]);

		backend.offline = false;
		banks.obstacle = null;
		await typeToken(form(), TOKEN);
		await press('Connect', form());
		await waitFor(() => section(NEW));
		await settle();
		expect(document.body).not.toHaveTextContent(reason);
	});
});

describe('an accepted token', () => {
	it('is never shown again', async () => {
		await openBanks();
		const form = await connectForm();
		await typeToken(form, TOKEN);
		await press('Connect', form);
		await waitFor(() => section(NEW));
		await settle();
		expectNowhere(TOKEN);
		expect(address()).toBe('/banks');

		// Neither in the forms that ask for another one,
		expect(field('Setup token', await connectForm())).toHaveValue('');
		expectNowhere(TOKEN);
		await openBanks();
		await press('Use a new token', section(NEW));
		const other = await screen.findByRole('form', { name: 'Use a new token' });
		expect(field('Setup token', other)).toHaveValue('');
		expectNowhere(TOKEN);

		// nor after coming back.
		await open('/accounts');
		await openBanks();
		expectNowhere(TOKEN);
		expect(field('Setup token', await connectForm())).toHaveValue('');
	});

	it('is not shown again, or sent again, when the page fails to refresh', async () => {
		await openBanks();
		const form = await connectForm();
		await typeToken(form, TOKEN);
		backend.offlineAfterSave = true;
		await press('Connect', form);
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();

		expectNowhere(TOKEN);
		backend.offline = backend.offlineAfterSave = false;
		// The answer to connecting has all there is to show, so a page may not need to refresh.
		if (screen.queryByRole('button', { name: 'Try again' })) {
			expect(statusText()).toMatch(/couldn't refresh/i);
			await press('Try again');
		}
		await waitFor(() => section(NEW));
		await settle();
		expectNowhere(TOKEN);
		expect(backend.sent).toEqual([connecting(TOKEN)]);
	});
});

describe('when the banks fail to load', () => {
	it('says why instead of that there are none, and loads on "Try again"', async () => {
		addBanks();
		backend.failNext('GET', /connections$/, 'The disk is full');
		await openBanks();

		await findAlert('The disk is full');
		expect(document.body).not.toHaveTextContent('No banks connected yet');

		await press('Try again');
		await waitFor(() => section(TWO_BANKS));
		expect(alertsIn(document.body)).toEqual([]);
	});
});
