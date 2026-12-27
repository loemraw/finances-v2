import { screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	findAlert,
	press,
	settle,
	textOf,
	transactions
} from '../accounts/testing/harness';
import { NOT_JOINED } from './testing/fake-transactions';
import {
	addBooks,
	click,
	detailsOf,
	dropDisabledFocus,
	inBooks,
	labels,
	listed,
	openList,
	openText,
	row,
	WHOLE_FOODS,
	written
} from './testing/helpers';

const PAYMENT = 'Card payment, Dec 22';
/** What the two are called as one. */
const JOINED = 'Checking → Sapphire, Dec 22';
const CLOSEST = 'Payment Thank You, Dec 23';
const FARTHER = 'Refund, Dec 18';
const QUESTION = 'Join these two into one move?';
const HALVES = 'Could be its other half';
/** Why the balance of an account is in the way, as the app says it. */
const UPDATED =
	'Joining these would change the balance of Sapphire at Chase, because of its update on 2026-12-23.';
const TO_COME =
	'Joining these would change the balance of Sapphire at Chase, because one of them is on 2026-12-28, which is still to come. Join them then.';

/** A payment to a card, once in each account, with a refund of the same amount before it. */
async function openPayment() {
	addBooks();
	backend.addAccount({ name: 'Sapphire', bank: 'Chase', kind: 'credit_card' });
	const card = '\n    Income:Other  -250.00 USD\n    Liabilities:Chase:Sapphire';
	const refund = transactions.add(`2026-12-18 ! Refund${card}`);
	const other = transactions.add(`2026-12-23 ! Payment Thank You${card}`);
	const id = transactions.add(
		'2026-12-22 ! Card payment\n    Expenses:Other  250.00 USD\n    Assets:Ally Bank:Checking'
	);
	await openList();
	await openText(PAYMENT, id);
	await waitFor(() => expect(labels()).not.toEqual({}));
	return { id, other, refund };
}

const halves = () => screen.getByRole('list', { name: HALVES });
const half = (name: string) => within(halves()).getByRole('button', { name: new RegExp(name) });

async function choose(name: string): Promise<void> {
	await press("It's a move");
	await waitFor(() => expect(half(name)).toBeEnabled());
	await click(half(name));
	await waitFor(() => expect(textOf(document.body)).toContain(QUESTION));
}

const question = () => screen.getByText(QUESTION).closest<HTMLElement>('[role], dialog, form')!;

describe('joining two transactions into a move', () => {
	it('offers what could be the other half, the closest first, and asks', async () => {
		const { id, other } = await openPayment();
		await press("It's a move");
		await waitFor(() => expect(halves()).toBeInTheDocument());
		const names = within(halves()).getAllByRole('button').map(textOf);
		expect(names).toEqual([`${CLOSEST}, Sapphire at Chase`, `${FARTHER}, Sapphire at Chase`]);

		await click(half(CLOSEST));
		await waitFor(() => expect(textOf(document.body)).toContain(QUESTION));
		for (const half of ['Card payment', 'Payment Thank You', 'Checking', 'Sapphire']) {
			expect(textOf(question()), 'both are shown').toContain(half);
		}
		const join = within(question()).getByRole('button', { name: 'Join them' });
		expect(join, 'the main button').toHaveAttribute('data-variant', 'primary');
		expect(document.querySelectorAll('[data-variant="primary"]')).toHaveLength(1);
		await settle();
		expect(backend.sent).toEqual([]);
		const [text, otherText] = [id, other].map((one) => transactions.textOf(one));
		await press('Join them');

		await waitFor(() => expect(listed()).not.toContain(CLOSEST));
		expect(backend.sent).toHaveLength(1);
		expect(backend.sent[0]).toMatchObject({
			path: `/api/transactions/${id}/join`,
			body: { expected: text, other, other_expected: otherText }
		});
		expect(transactions.get(id).kind).toBe('move');
		expect(listed().filter((who) => who === JOINED)).toHaveLength(1);
		expect(listed()).not.toContain(PAYMENT);
		await waitFor(() => expect(screen.queryByText(QUESTION)).toBeNull());
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it.each([
		{ from: PAYMENT, other: CLOSEST },
		{ from: CLOSEST, other: PAYMENT }
	])('leaves the focus on the joined move, joined from $from', async ({ from, other }) => {
		const { id, other: otherId } = await openPayment();
		// It's between the two in the list, so the move isn't where the other half was.
		transactions.add(
			'2026-12-22 * Bakery\n    Expenses:Rent  4.00 USD\n    Assets:Ally Bank:Checking'
		);
		if (from !== PAYMENT) {
			await click(detailsOf(PAYMENT));
			await openText(from, otherId);
			await waitFor(() => expect(labels()).not.toEqual({}));
		}
		await choose(other);
		const release = backend.hold('POST', /\/join$/);
		await click(screen.getByRole('button', { name: 'Join them' }));
		await waitFor(() => expect(backend.sent).toHaveLength(1));
		await settle();
		dropDisabledFocus();
		release();

		await waitFor(() => expect(listed()).toContain(JOINED));
		expect(transactions.get(id).kind).toBe('move');
		await settle();
		dropDisabledFocus();
		await settle();
		// It's in the row of the move, or in its details right below.
		const at = document.activeElement?.closest('tr, [role="row"]') ?? null;
		expect(at, `${document.activeElement?.tagName} is in the list`).not.toBeNull();
		expect([row(JOINED), row(JOINED).nextElementSibling].includes(at)).toBe(true);
	});

	it('changes nothing for "Keep both"', async () => {
		const { id } = await openPayment();
		const before = written();
		await choose(CLOSEST);
		await press('Keep both');

		await waitFor(() => expect(screen.queryByText(QUESTION)).toBeNull());
		await settle();
		expect(backend.sent).toEqual([]);
		expect(listed()).toEqual(expect.arrayContaining([PAYMENT, CLOSEST]));
		expect(inBooks(id)).toBe(before);
		expect(document.body, 'the focus is not lost').not.toHaveFocus();
	});

	const changeIn = (id: string, words: string, others: string) =>
		transactions.edit(id, transactions.textOf(id).replace(words, others));

	it.each([
		{
			what: 'this one changed',
			act: ({ id }: { id: string }) => changeIn(id, 'Expenses:Other', 'Expenses:Rent'),
			why: NOT_JOINED.changed
		},
		{
			what: 'the other half changed',
			act: ({ other }: { other: string }) => changeIn(other, 'Income:Other', 'Income:Gifts'),
			why: NOT_JOINED.otherChanged
		},
		{
			what: 'the other half is gone',
			act: ({ other }: { other: string }) => transactions.drop(other),
			why: NOT_JOINED.otherGone
		},
		{
			what: 'an update of the balance is in the way',
			act: () => backend.failNext('POST', /\/join$/, UPDATED, 422),
			why: UPDATED
		},
		{
			what: 'one of them is still to come',
			act: () => backend.failNext('POST', /\/join$/, TO_COME, 422),
			why: TO_COME
		}
	])('joins nothing when $what, and says which one it is about', async ({ act, why }) => {
		const books = await openPayment();
		await choose(CLOSEST);
		act(books);
		await press('Join them');

		await findAlert(why);
		await settle();
		expect(screen.getAllByRole('alert').map(textOf), 'that and nothing else').toEqual([why]);
		expect(backend.saved).toEqual([]);
		expect(transactions.get(books.id).kind).toBe('spending');
		expect(detailsOf(PAYMENT)).toBeInTheDocument();
	});

	it('says why it failed', async () => {
		await openPayment();
		await choose(CLOSEST);
		backend.failNext('POST', /\/join$/, 'The disk is full');
		await press('Join them');

		await findAlert('The disk is full');
		await settle();
		expect(listed()).toEqual(expect.arrayContaining([PAYMENT, CLOSEST]));
	});

	it('offers nothing when there is no other half', async () => {
		const { wholeFoods } = addBooks();
		await openList();
		await openText(WHOLE_FOODS, wholeFoods);
		await press("It's a move");
		await settle();
		expect(screen.queryByRole('list', { name: HALVES })).toBeNull();
	});

	it('leaves the move by hand when the halves cannot be loaded', async () => {
		addBooks();
		backend.failAll('GET', /\/halves$/, 'The disk is full');
		await openList();
		await openText(WHOLE_FOODS, transactions.all[1]!.id);
		const button = await screen.findByRole('button', { name: "It's a move" });
		await waitFor(() => expect(button).toBeEnabled());
		await click(button);
		await settle();
		expect(screen.queryByRole('list', { name: HALVES })).toBeNull();
		expect(screen.getByRole('textbox', { name: 'hledger text' })).toBeInTheDocument();
	});
});
