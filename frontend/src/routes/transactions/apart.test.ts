import { fireEvent, screen, waitFor } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	press,
	settle,
	statusText,
	textOf,
	transactions
} from '../accounts/testing/harness';
import { NO_MOVE } from './testing/fake-transactions';
import {
	addBooks,
	detailsOf,
	expectMoney,
	listed,
	openList,
	openText,
	WHOLE_FOODS,
	words
} from './testing/helpers';

const APART = 'These are two transactions';
const MOVE = 'Online transfer, Dec 22';
const OUT = 'Birthday present, Dec 22';
const IN = 'Refund, Dec 21';

/** Two that a sync took for one move, because their amounts are the same. */
function addMove(): string {
	addBooks();
	return transactions.addRecognized(
		'2026-12-22 ! Online transfer\n    Assets:Ally Bank:Checking  -75.10 USD\n    Assets:Ally Bank:Savings',
		[
			'2026-12-22 ! Birthday present\n    Assets:Ally Bank:Checking  -75.10 USD\n    Expenses:Unknown',
			'2026-12-21 ! Refund\n    Assets:Ally Bank:Savings  75.10 USD\n    Expenses:Unknown'
		]
	);
}

const button = () => screen.queryByRole('button', { name: APART });

describe('a move that a sync recognized', () => {
	it('becomes two transactions again, which are in the list at once', async () => {
		const id = addMove();
		await openList();
		expect(listed()).toHaveLength(5);
		await screen.findByRole('link', { name: '4 to review' });
		expect(button(), 'only in its details').toBeNull();
		await openText(MOVE, id);
		await press(APART);

		await waitFor(() => expect(listed().slice(0, 2)).toEqual([OUT, IN]));
		await settle();
		expect(listed()).toHaveLength(6);
		expect(listed()).not.toContain(MOVE);
		expectMoney(words(OUT), '−75.10');
		expectMoney(words(IN), '75.10');
		await screen.findByRole('link', { name: '5 to review' });
		expect(backend.sent).toEqual([
			{ method: 'POST', path: `/api/transactions/${id}/apart`, body: {} }
		]);
		expect(screen.queryByRole('alert')).toBeNull();

		await settle();
		if (!screen.queryByLabelText('hledger text')) await fireEvent.click(detailsOf(OUT));
		await waitFor(() => expect(screen.getByLabelText('hledger text')).toBeVisible());
		expect(button(), 'it is no move any more').toBeNull();
	});

	it('is the only thing that can be taken apart', async () => {
		addBooks();
		const move = '2026-12-22 * To savings\n    Assets:Ally Bank:Checking  -75.10 USD';
		const byHand = transactions.add(`${move}\n    Assets:Ally Bank:Savings`);
		await openList();
		await openText('To savings, Dec 22', byHand);
		await settle();
		expect(button()).toBeNull();
	});

	it.each([
		{ why: 'it is none any more', reason: NO_MOVE },
		{ why: 'saving fails', reason: 'The disk is full' },
		{ why: 'the app is unreachable', reason: "Couldn't reach the app" }
	])('stays one when $why, and says so', async ({ reason }) => {
		const id = addMove();
		await openList();
		await openText(MOVE, id);
		if (reason === "Couldn't reach the app") backend.offline = true;
		else backend.failNext('POST', /apart$/, reason, reason === NO_MOVE ? 409 : 500);
		await press(APART);

		await waitFor(() => {
			expect(screen.queryAllByRole('alert').map(textOf).join()).toContain(reason);
		});
		backend.offline = false;
		await settle();
		expect(listed()).toHaveLength(5);
		expect(statusText()).not.toMatch(/two transactions/i);

		await press(APART);
		await waitFor(() => expect(listed().slice(0, 2)).toEqual([OUT, IN]));
		await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
	});

	it('does not claim that nothing happened when only the answer is lost', async () => {
		const id = addMove();
		await openList();
		await openText(MOVE, id);
		backend.losesAnswer = true;
		await press(APART);

		// The list says what is true, and nothing is sent again by itself.
		await waitFor(() => expect(listed().slice(0, 2)).toEqual([OUT, IN]));
		await settle();
		expect(textOf(document.body)).toMatch(/may not have been|(isn't|not) clear/i);
		expect(backend.sent).toHaveLength(1);
	});

	it('is taken apart once, however often the button is pressed', async () => {
		const id = addMove();
		await openList();
		await openText(MOVE, id);
		const release = backend.hold('POST', /apart$/);
		await press(APART);
		await waitFor(() => expect(backend.sent).toHaveLength(1));
		button()?.click(); // which does nothing
		await settle();
		expect(listed(), 'not before it is saved').toContain(MOVE);
		release();

		await waitFor(() => expect(listed()).toHaveLength(6));
		await settle();
		expect(backend.sent).toHaveLength(1);
		expect(listed()).toContain(WHOLE_FOODS);
	});
});
