import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	close,
	findAlert,
	linksAbove,
	offersOlder,
	OLDER,
	open,
	pick,
	prepare,
	press,
	settle,
	statusText,
	textOf
} from '../accounts/testing/harness';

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

function addChanges(): void {
	backend.addChange({
		at: '2026-12-15T14:05:00Z',
		message: 'Rename Everyday to Checking',
		diff: '-account Assets:Everyday\n+account Assets:Checking',
		refusal: 'Checking was changed again later'
	});
	backend.addChange({
		at: '2026-12-25T01:05:00Z', // which is still the 24th in New York
		message: 'Update Checking',
		diff: '+2026-12-24 Statement'
	});
}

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
		expect(update).toContain('2026-12-24 Statement');
		const rename = textOf(about('Rename Everyday to Checking'));
		expect(rename).toMatch(/Dec 15/);
		expect(rename).toMatch(/\b0?9:05/);
		expect(rename).toContain('account Assets:Everyday');
		expect(rename).toContain('account Assets:Checking');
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

	it('shows 50 at a time, and the older ones when asked', async () => {
		for (let number = 1; number <= 59; number++) {
			const at = new Date(Date.UTC(2026, 10, 1, 12, number)).toISOString();
			backend.addChange({ at, message: `Change ${number}.`, diff: '+' });
		}
		await openHistory();
		expect(document.body).toHaveTextContent('Change 59.');
		expect(document.body).toHaveTextContent('Change 10.');
		expect(document.body).not.toHaveTextContent('Change 9.');

		await pick(OLDER);

		await waitFor(() => expect(document.body).toHaveTextContent('Change 9.'));
		expect(document.body).toHaveTextContent('New books');
		expect(offersOlder(), 'nothing is older').toBe(false);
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
