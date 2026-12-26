import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	close,
	findAlert,
	linksAbove,
	offersOlder,
	open,
	prepare,
	press,
	settle,
	showOlderFromKeyboard,
	statusText,
	textOf
} from '../accounts/testing/harness';
import { diffOf } from '../accounts/testing/fake-backend';

const UNDO = /^undo/i;

/** All that is shown about a change: the largest element with its message and no other's. */
function about(message: string): HTMLElement {
	const others = backend.changes
		.map((change) => change.message)
		.filter((m) => !message.includes(m));
	let element = screen.getByText(message);
	while (element.parentElement && element.parentElement !== document.body) {
		const around = textOf(element.parentElement);
		if (others.some((other) => around.includes(other))) break;
		element = element.parentElement;
	}
	return element;
}

const undoOf = (message: string) => within(about(message)).getByRole('button', { name: UNDO });

/** Whether a change is said to be undone. One that is can't be undone again. */
function isUndone(message: string): boolean {
	const says = /\bUndone\b/.test(textOf(about(message)));
	const button = within(about(message)).queryByRole('button', { name: UNDO });
	expect(button === null, `"${message}" has no Undo button`).toBe(says);
	return says;
}

function addChanges(): void {
	backend.addChange({
		at: '2026-12-15T14:05:00Z',
		message: 'Rename Everyday to Checking',
		diff: diffOf('accounts.journal', {
			removed: ['account Assets:Everyday  ; kind:checking'],
			added: ['account Assets:Checking  ; kind:checking']
		}),
		refusal: 'Checking was changed again later'
	});
	backend.addChange({
		at: '2026-12-25T01:05:00Z', // which is still the 24th in New York
		message: 'Update Checking',
		diff: diffOf('2026.journal', { added: ['2026-12-24 Statement'] })
	});
}

const focused = () => document.activeElement as HTMLElement;

async function openHistory(): Promise<void> {
	await open('/history');
	await screen.findByRole('heading', { level: 1, name: 'History' });
}

describe('the history', () => {
	it('lists every change, newest first, with its time and what changed in the files', async () => {
		addChanges();
		await openHistory();

		expect(linksAbove(), 'a main section has nothing above it').toEqual([]);
		const words = textOf(document.body);
		const order = ['Update Checking', 'Rename Everyday to Checking', 'New books'];
		const places = order.map((message) => words.indexOf(message));
		expect(places).not.toContain(-1);
		expect(places).toEqual([...places].sort((a, b) => a - b));

		const update = textOf(about('Update Checking'));
		expect(update).toMatch(/Dec 24/);
		expect(update).toMatch(/\b(8|20):05/);
		expect(update).toContain('2026.journal');
		expect(update).toContain('2026-12-24 Statement');
		const rename = textOf(about('Rename Everyday to Checking'));
		expect(rename).toMatch(/Dec 15/);
		expect(rename).toMatch(/\b0?9:05/);
		expect(rename).toContain('accounts.journal');
		expect(rename).toContain('account Assets:Everyday');
		expect(rename).toContain('account Assets:Checking');
	});

	it('keeps a long change closed until asked, and shows a short one', async () => {
		addChanges();
		const added = Array.from({ length: 12 }, (_, index) => [
			`2026-12-10 Shop ${index + 1}.`,
			'    Expenses:Groceries  12.50 USD',
			'    Assets:Checking'
		]).flat();
		backend.addChange({
			at: '2026-12-25T01:30:00Z',
			message: 'Import the bank statement',
			diff:
				diffOf('2026.journal', { added }) +
				diffOf('prices.journal', { added: ['P 2026-12-10 VTI 295 USD'] })
		});
		await openHistory();
		const change = () => about('Import the bank statement');
		const isShown = (words: string) =>
			within(change())
				.queryAllByText(words, { exact: false })
				.some((element) => !element.closest('[hidden], details:not([open])'));

		expect(textOf(about('Update Checking'))).toContain('2026-12-24 Statement');
		expect(isShown('Shop 12.')).toBe(false);
		const [open, ...others] = within(change())
			.getAllByRole('button')
			.filter((button) => !UNDO.test(button.textContent?.trim() ?? ''));
		expect(others).toEqual([]);
		expect(open, 'it says what it opens').toHaveAccessibleName(expect.stringMatching(/\w+ \w+/));

		open!.click();

		await waitFor(() => expect(isShown('Shop 12.')).toBe(true));
		for (const words of ['Shop 1.', '2026.journal', 'prices.journal', 'VTI 295 USD']) {
			expect(isShown(words), words).toBe(true);
		}
		expect(undoOf('Import the bank statement')).toBeEnabled();
		expect(backend.sent).toEqual([]);
	});

	it('is there as soon as the page is', async () => {
		addChanges();
		const show = await prepare('/history');
		const byHand = backend.answerByHand();
		await show();

		expect(document.body).toHaveTextContent('Update Checking');
		expect(document.body).not.toHaveTextContent('Loading');
		byHand.stop();
	});

	it('undoes a change, and then lists that as the newest', async () => {
		const dollar = backend.addDollar();
		backend.addAccount({ name: 'Everyday' }, [[dollar, ['2026-12-15', '100']]]);
		addChanges();
		await openHistory();
		const { id } = backend.changes[0]!;

		undoOf('Update Checking').click();

		expect(await screen.findByText('Undo: Update Checking')).toBeVisible();
		expect(backend.sent.map(({ method, path }) => `${method} ${path}`)).toEqual([
			`POST /api/history/${id}/undo`
		]);
		expect(screen.queryByRole('alert')).toBeNull();
		const words = textOf(document.body);
		expect(words.indexOf('Undo: Update Checking')).toBeLessThan(words.indexOf('New books'));
		await waitFor(() => expect(undoOf('Undo: Update Checking')).toBeEnabled());
	});

	it('says which change was undone, and offers to undo only the others', async () => {
		addChanges();
		const { id } = backend.changes[0]!;
		const at = '2026-12-25T01:10:00Z';
		const diff = diffOf('2026.journal', { removed: ['2026-12-24 Statement'] });
		backend.addChange({ at, message: 'Undo: Update Checking', diff, undoes: id });
		await openHistory();

		expect(isUndone('Update Checking')).toBe(true);
		expect(isUndone('Undo: Update Checking')).toBe(false);
		expect(isUndone('Rename Everyday to Checking')).toBe(false);
	});

	it('brings the button back when the undo is undone', async () => {
		addChanges();
		await openHistory();
		expect(isUndone('Update Checking')).toBe(false);

		undoOf('Update Checking').click();
		await screen.findByText('Undo: Update Checking');
		await waitFor(() => expect(isUndone('Update Checking')).toBe(true));
		expect(isUndone('Rename Everyday to Checking')).toBe(false);
		await waitFor(() => expect(undoOf('Undo: Update Checking')).toBeEnabled());

		undoOf('Undo: Update Checking').click();
		await screen.findByText('Redo: Update Checking');
		await waitFor(() => expect(undoOf('Update Checking')).toBeEnabled());
		expect(isUndone('Update Checking')).toBe(false);
		expect(isUndone('Undo: Update Checking')).toBe(true);
		expect(isUndone('Redo: Update Checking')).toBe(false);
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('says why a change cannot be undone any more', async () => {
		addChanges();
		await openHistory();

		undoOf('Rename Everyday to Checking').click();

		await findAlert('Checking was changed again later');
		expect(backend.saved).toEqual([]);
		expect(backend.changes).toHaveLength(3);
		for (const message of ['Rename Everyday to Checking', 'Update Checking']) {
			expect(undoOf(message)).toBeEnabled();
		}
	});

	it('does not offer to undo how the books began', async () => {
		addChanges();
		await openHistory();

		const undo = within(about('New books')).queryByRole('button', { name: UNDO });
		expect(undo === null || (undo as HTMLButtonElement).disabled).toBe(true);
	});

	it('undoes once when the button is pressed twice, and nothing else meanwhile', async () => {
		addChanges();
		await openHistory();
		const release = backend.hold('POST', /undo$/);
		const undo = undoOf('Update Checking');

		undo.click();
		await settle();
		undo.click();
		expect(undoOf('Rename Everyday to Checking')).toBeDisabled();
		release();

		expect(await screen.findByText('Undo: Update Checking')).toBeVisible();
		await settle();
		expect(backend.sent).toHaveLength(1);
	});

	it('does not look like a failure when only the page cannot refresh', async () => {
		addChanges();
		await openHistory();
		backend.offlineAfterSave = true;
		undoOf('Update Checking').click();

		await waitFor(() => expect(statusText()).toMatch(/couldn't refresh/i));
		expect(screen.queryByRole('alert')).toBeNull();
		for (const button of screen.queryAllByRole('button', { name: UNDO })) {
			expect(button).toBeDisabled();
		}

		backend.offline = false;
		await press('Try again');

		expect(await screen.findByText('Undo: Update Checking')).toBeVisible();
		await waitFor(() => expect(statusText()).not.toMatch(/couldn't refresh/i));
		expect(backend.sent).toHaveLength(1);
	});

	/** 59 changes and the beginning of the books, which is one page and ten more. */
	function addManyChanges(): void {
		for (let number = 1; number <= 59; number++) {
			const at = new Date(Date.UTC(2026, 10, 1, 12, number)).toISOString();
			backend.addChange({
				at,
				message: `Change ${number}.`,
				diff: diffOf('2026.journal', { added: ['; A comment'] })
			});
		}
	}

	it('shows 50 at a time, and the older ones when asked', async () => {
		addManyChanges();
		await openHistory();
		expect(document.body).toHaveTextContent('Change 59.');
		expect(document.body).toHaveTextContent('Change 10.');
		expect(document.body).not.toHaveTextContent('Change 9.');

		await press('Show older');

		await waitFor(() => expect(document.body).toHaveTextContent('Change 9.'));
		expect(document.body).toHaveTextContent('New books');
		expect(offersOlder(), 'nothing is older').toBe(false);
	});

	it('moves the focus to the first older change once there is nothing older to ask for', async () => {
		addManyChanges();
		await openHistory();

		await showOlderFromKeyboard();

		await waitFor(() => expect(offersOlder()).toBe(false));
		await waitFor(() => expect(about('Change 9.')).toContainElement(focused()));
	});

	it.each([
		{ why: 'the app is unreachable', reason: "Couldn't reach the app", isOffline: true },
		{ why: 'it fails to load', reason: 'The database is locked', isOffline: false }
	])('offers "Try again" when $why', async ({ reason, isOffline }) => {
		addChanges();
		const stop = backend.failAll('GET', /history/, 'The database is locked');
		backend.offline = isOffline;
		await open('/history');
		await findAlert(reason);

		stop();
		backend.offline = false;
		await press('Try again');

		await waitFor(() => expect(document.body).toHaveTextContent('Update Checking'));
		expect(screen.queryByRole('alert')).toBeNull();
		close();
	});
});
