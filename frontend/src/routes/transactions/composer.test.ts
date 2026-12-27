import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import { goToEndOf, select, underlinedIn } from '$lib/ui/testing/editor';
import {
	backend,
	choose,
	findAlert,
	press,
	settle,
	textOf,
	transactions
} from '../accounts/testing/harness';
import {
	amountOfWhat,
	EMPTY_LINE,
	NO_DATE,
	swallowed,
	UNBALANCED,
	type Reading
} from './testing/fake-transactions';
import {
	addBooks,
	askedAbout,
	inBooks,
	editor,
	labels,
	openList,
	openText,
	picker,
	pressKey,
	rewrite,
	typeAt,
	WHOLE_FOODS,
	write,
	written
} from './testing/helpers';

const NO_ANSWER = "Couldn't reach the app";
const READ = /\/entries\/read$/;
const STORE = 'Big Store, Dec 5';
const GROCERIES = 'Food: Groceries, a category';
/** What is said about the card when nobody knows what it takes. */
const CARD = 'Sapphire at Chase, a credit card';

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const description = () => {
	const ids = (editor().getAttribute('aria-describedby') ?? '').split(' ');
	const said = ids.map((id) => document.getElementById(id)?.textContent ?? '').join(' ');
	return said.replaceAll('\u00a0', ' ');
};

/** Opens a purchase with a card, whose line has no amount, once it has its labels. */
async function openStore(mark = '! ', comment = ''): Promise<string> {
	addBooks();
	backend.addAccount({ name: 'Sapphire', bank: 'Chase', kind: 'credit_card' });
	const { id: card } = backend.accountCalled('Sapphire')!;
	const id = transactions.add(
		`2026-12-05 ${mark}Big Store${comment}\n    Expenses:Food:Groceries  62.10 USD\n    ${card}`
	);
	await openList();
	await openText(STORE, id);
	await waitFor(() => expect(labels()[2]).toBe('Food: Groceries, a category'));
	return id;
}

describe('the labels in a text', () => {
	it('say what hledger understood, also to a screen reader', async () => {
		const id = await openStore();

		const said = labels();
		expect(said).toMatchObject({ 1: 'To review', 2: 'Food: Groceries, a category' });
		expect(said[3]).toMatch(/^Sapphire at Chase, a credit card\b.*takes the rest, .?62\.10 USD$/);
		for (const [line, label] of Object.entries(said)) {
			expect(description()).toContain(`Line ${line}: ${label}`);
		}
		expect(written(), 'they are no part of the text').toBe(inBooks(id));
		expect(backend.sent).toEqual([]);
	});

	it.each(['* ', ''])('do not say "To review" for the mark "%s"', async (mark) => {
		await openStore(mark);
		expect(labels()[1] ?? '').not.toMatch(/to review/i);
	});

	it('go by what hledger answers, and by nothing else', async () => {
		const usd = (quantity: string) => [{ asset: 'USD', quantity }];
		const answer: Reading = {
			review: null,
			parts: [
				{ line: 2, account: 'Expenses:Rent', amounts: usd('1'), is_rest: false, is_new: false },
				{ line: 3, account: 'Expenses:Fun', amounts: usd('-7.25'), is_rest: true, is_new: true }
			],
			problem: null
		};
		const { wholeFoods } = addBooks();
		backend.serve([['POST', READ, () => ({ status: 200, body: answer })]]);
		await openList();
		await openText(WHOLE_FOODS, wholeFoods);

		await waitFor(() => expect(labels()[2]).toBe('Rent, a category'));
		expect(labels()[1]).toBeUndefined();
		expect(labels()[3]).toMatch(/^Fun\b.*takes the rest, .?7\.25 USD$/);
		// The spec has no words for a name that isn't in the books.
		expect(labels()[3]).toMatch(/n't in|\bnew\b/i);
	});

	it('are gone as soon as they may be wrong, until hledger has read the text again', async () => {
		await openStore();
		const { length } = backend.reads;
		const release = backend.hold('POST', READ);
		await rewrite('Food:Groceries', 'Household');

		// Only the line with the change may say something wrong, and the rest, which depends on all.
		expect(labels()).toEqual({ 1: 'To review', 3: CARD });
		expect(description()).toContain('To review');
		expect(description(), 'a screen reader hears nothing wrong either').not.toMatch(
			/Groceries|takes the rest/
		);
		await waitFor(() => expect(backend.reads.length).toBeGreaterThan(length));
		await settle();
		expect(labels()).toEqual({ 1: 'To review', 3: CARD });
		release();

		await waitFor(() => expect(labels()[2]).toBe('Household, a category'));
		expect(labels()[3]).toMatch(/takes the rest, .?62\.10 USD$/);
		expect(description()).toContain('Household, a category');
	});

	it('stay while the text has a mistake, but not on its line and not what depends on it', async () => {
		await openStore();
		await rewrite('62.10 USD', '62.1x USD');
		expect(labels()).toEqual({ 1: 'To review', 3: CARD });

		await waitFor(() => expect(underlinedIn(editor())).not.toBe(''), { timeout: 3000 });
		expect(underlinedIn(editor()).trim(), 'the place of the mistake, and no other').toBe(
			'Expenses:Food:Groceries  62.1x USD'
		);
		expect(labels()).toEqual({ 1: 'To review', 3: CARD });
		expect(description()).toContain(`Line 3: ${CARD}`);
		expect(description()).not.toMatch(/Groceries|takes the rest/);

		await rewrite('62.1x', '62.15');
		expect(underlinedIn(editor())).toBe('');
		await waitFor(() => expect(labels()).toMatchObject({ 1: 'To review', 2: GROCERIES }));
		expect(labels()[3]).toMatch(
			/^Sapphire at Chase, a credit card\b.*takes the rest, .?62\.15 USD$/
		);
	});

	it('stay at their lines when one that cannot be read yet comes in between', async () => {
		await openStore();
		goToEndOf(editor(), 2);
		await pressKey(editor(), 'Enter');
		await typeAt('Exp');
		await pressKey(editor(), 'Escape');
		expect(written().split('\n')[2]!.trim()).toBe('Exp');

		const expectThem = () => {
			expect(labels()).toMatchObject({ 1: 'To review', 4: CARD });
			expect(labels()[3], 'nobody knows what the new one is').toBeUndefined();
		};
		expectThem();
		await waitFor(() => expect(textOf(document.body)).toContain(UNBALANCED), { timeout: 3000 });
		expectThem();
	});

	it('are all gone when the app stops answering, also those next to a mistake', async () => {
		await openStore();
		await rewrite('62.10 USD', '62.1x USD');
		await waitFor(() => expect(underlinedIn(editor())).not.toBe(''), { timeout: 3000 });
		expect(labels()).not.toEqual({});
		backend.offline = true;
		await rewrite('62.1x', '62.1y');

		await waitFor(() => expect(textOf(document.body)).toContain(NO_ANSWER), { timeout: 3000 });
		expect(labels()).toEqual({});
		expect(underlinedIn(editor()), 'nobody knows whether it is still wrong').toBe('');

		backend.offline = false;
		await rewrite('62.1y', '62.1z');
		await waitFor(() => expect(underlinedIn(editor())).not.toBe(''), { timeout: 3000 });
		expect(description(), 'what was known before is no longer sure').not.toMatch(
			/Groceries|takes the rest/
		);
	});

	it('keep an amount and its asset on one line', async () => {
		await openStore();
		const label = editor().children[2]!.querySelector('[data-ui="editor-label"]')!;
		expect(label.textContent).toMatch(/62\.10\sUSD$/);
		// Either the space between them doesn't break, or they are in an element of their own.
		const isTogether =
			label.textContent.includes('62.10\u00a0USD') ||
			[...label.querySelectorAll('*')].some((part) => /^\D?62\.10\sUSD$/.test(part.textContent));
		expect(isTogether, label.innerHTML).toBe(true);
	});

	it('say the new rest after an amount has changed', async () => {
		await openStore();
		await rewrite('62.10', '70.35');
		expect(labels()[3] ?? '').not.toMatch(/62\.10|70\.35/);
		await waitFor(() => expect(labels()[3]).toMatch(/takes the rest, .?70\.35 USD$/));
	});

	it('are asked for with the transaction that the text would replace', async () => {
		// Without it, hledger can't tell what an account holds or which shares are left.
		const id = await openStore();
		await rewrite('62.10', '70.35');
		await waitFor(() => expect(askedAbout().at(-1)).toBe(written()));
		expect(transactions.askedFor.at(-1)).toBe(id);
	});

	it('wait until someone pauses, and ask once for what is typed at a stretch', async () => {
		await openStore();
		const { length } = transactions.asked;
		const typed = ['Big Store', 'Bi', 'Bik', 'Bike', 'Bike shop'];
		for (const [index, word] of typed.slice(1).entries()) {
			await rewrite(typed[index]!, word);
			await wait(40);
		}
		await waitFor(() => expect(askedAbout().at(-1)).toBe(written()));
		await wait(500);
		expect(transactions.asked).toHaveLength(length + 1);
	});

	it.each([
		{ what: 'before the newer one is answered', isFirst: true },
		{ what: 'after the newer one is answered', isFirst: false }
	])('ignore an answer to an older text that comes $what', async ({ isFirst }) => {
		await openStore();
		const asksFor = (word: string) =>
			waitFor(() => expect(transactions.asked.at(-1)).toContain(word));
		const older = backend.hold('POST', READ);
		await rewrite('Food:Groceries', 'Household');
		await wait(450);
		backend.holdNoMore();
		const newer = backend.hold('POST', READ);
		await rewrite('Household', 'Rent');
		await wait(450);

		if (isFirst) {
			older();
			await settle();
			expect(labels()[2]).toBeUndefined();
			newer();
			await asksFor('Rent');
		} else {
			newer();
			await waitFor(() => expect(labels()[2]).toBe('Rent, a category'));
			older();
		}
		await waitFor(() => expect(labels()[2]).toBe('Rent, a category'));
		await settle();
		expect(labels()[2]).toBe('Rent, a category');
	});

	it('do not stand in the way when hledger cannot be asked', async () => {
		const id = await openStore();
		backend.failAll('POST', READ, 'The disk is full');
		await rewrite('Food:Groceries', 'Household');
		await wait(1500);

		expect(labels()[2]).toBeUndefined();
		expect(description()).not.toContain('Groceries');
		expect(screen.queryByRole('alert')).toBeNull();
		await press('Save');
		await waitFor(() => expect(inBooks(id)).toContain('Expenses:Household'));
	});

	it('are off when the app does not answer, which is said, and nothing typed is lost', async () => {
		await openStore();
		const buttons = () => {
			const group = screen.queryByRole('group', { name: 'Change the text' });
			return group ? within(group).queryAllByRole<HTMLButtonElement>('button') : [];
		};
		expect(buttons().some((button) => !button.disabled)).toBe(true);
		backend.offline = true;
		await rewrite('62.10', '70.35');
		const typed = written();

		await waitFor(() => expect(textOf(document.body)).toContain(NO_ANSWER), { timeout: 3000 });
		expect(labels()).toEqual({});
		expect(buttons().filter((button) => !button.disabled)).toEqual([]);
		expect(written()).toBe(typed);
		expect(editor()).toHaveFocus();

		backend.offline = false;
		await rewrite('70.35', '70.36');
		await waitFor(() => expect(labels()[3]).toMatch(/takes the rest, .?70\.36 USD$/));
		expect(textOf(document.body)).not.toContain(NO_ANSWER);
		expect(buttons().some((button) => !button.disabled)).toBe(true);
	});
});

describe('a text that hledger cannot read', () => {
	const complaints = (why: string) => textOf(document.body).split(why).length - 1;

	it('is no error while someone is typing, and says why a second after the last key', async () => {
		await openStore();
		await rewrite('2026-12-05', '2026-1');
		for (let count = 0; count < 4; count++) {
			await wait(450);
			expect(complaints(NO_DATE)).toBe(0);
			await rewrite(count % 2 ? '2026-13' : '2026-1 ', count % 2 ? '2026-1' : '2026-13 ');
		}
		await rewrite('2026-1 ', '2026-13-05 ');
		const typedAt = performance.now();
		expect(underlinedIn(editor())).toBe('');

		await waitFor(() => expect(complaints(NO_DATE)).toBe(1), { timeout: 3000, interval: 20 });
		const waited = performance.now() - typedAt;
		expect(waited).toBeGreaterThan(950);
		expect(waited).toBeLessThan(2500);
		expect(underlinedIn(editor()), 'the line it is about').toBe('2026-13-05 ! Big Store');
		expect(labels(), 'the other lines are as they were').toEqual({ 2: GROCERIES, 3: CARD });

		await rewrite('2026-13-05', '2026-12-05');
		expect(complaints(NO_DATE), 'someone is typing again').toBe(0);
		expect(underlinedIn(editor())).toBe('');
		await waitFor(() => expect(labels()[1]).toBe('To review'));
		await wait(900);
		expect(complaints(NO_DATE)).toBe(0);
	});

	it.each([
		{ what: 'parts that do not add up', typed: 'Sapphire  -1.00 USD', why: UNBALANCED },
		{ what: 'a number without an asset', typed: 'Sapphire  -62.10', why: amountOfWhat('-62.10') }
	])('is told once when saving was refused for the same reason: $what', async ({ typed, why }) => {
		const id = await openStore();
		const before = inBooks(id);
		await write(before.replace('Sapphire', typed));
		await press('Save');
		await findAlert(why);
		await wait(1300);

		expect(complaints(why)).toBe(1);
		expect(inBooks(id)).toBe(before);
	});

	it.each([
		{ what: 'is empty', type: () => rewrite('62.10 USD', '62.10 USD\n') },
		{
			what: 'was started with Enter',
			type: async () => {
				goToEndOf(editor(), 2);
				await pressKey(editor(), 'Enter');
			}
		}
	])('is no error while the cursor is on a line that $what', async ({ type }) => {
		await openStore();
		await type();
		expect(written().split('\n')).toHaveLength(4);
		expect(written().split('\n')[2]!.trim()).toBe('');
		await wait(2000);
		expect(complaints(EMPTY_LINE)).toBe(0);
		expect(underlinedIn(editor())).toBe('');

		goToEndOf(editor(), 4);
		await waitFor(() => expect(complaints(EMPTY_LINE)).toBe(1), { timeout: 3000 });
	});

	it('asks what a number is an amount of if it is left without an asset', async () => {
		await openStore();
		await rewrite('62.10 USD', '');
		await typeAt('20');
		await pressKey(editor(), 'Escape');
		select(editor(), 'Big Store', 0);

		await waitFor(() => expect(complaints(amountOfWhat('20'))).toBe(1), { timeout: 3000 });
		expect(labels()).toEqual({ 1: 'To review', 3: CARD });
	});
});

describe('the message of a save that failed', () => {
	const said = (why: string) => textOf(document.body).split(why).length - 1;
	const undo = () => fireEvent.keyDown(editor(), { key: 'z', ctrlKey: true });

	/** Saves a text whose parts don't add up. */
	async function saveInVain(): Promise<void> {
		await openStore();
		await rewrite('Sapphire', 'Sapphire  -1.00 USD');
		await press('Save');
		await findAlert(UNBALANCED);
		await settle();
		expect(said(UNBALANCED)).toBe(1);
	}

	it.each([
		{ how: 'an undo', fix: undo },
		{ how: 'typing', fix: () => rewrite('-1.00', '-62.10') }
	])('goes with $how, and none comes when the text is right', async ({ fix }) => {
		await saveInVain();
		await fix();
		await settle();
		expect(screen.queryByRole('alert')).toBeNull();
		expect(said(UNBALANCED)).toBe(0);

		await waitFor(() => expect(labels()[3]).toContain(CARD));
		await wait(1500);
		expect(screen.queryByRole('alert')).toBeNull();
		expect(said(UNBALANCED)).toBe(0);
	});

	it('goes with typing, and comes back once if the text is still wrong', async () => {
		await saveInVain();
		await rewrite('-1.00', '-2.00');
		const typedAt = performance.now();
		await settle();
		expect(said(UNBALANCED), 'nobody complains while someone is typing').toBe(0);

		await waitFor(() => expect(said(UNBALANCED)).toBeGreaterThan(0), { timeout: 3000 });
		expect(performance.now() - typedAt).toBeGreaterThan(950);
		await wait(500);
		expect(said(UNBALANCED)).toBe(1);
	});

	it('goes with typing when the app could not be reached', async () => {
		await openStore();
		await rewrite('62.10', '70.35');
		backend.failNext('PUT', /./, undefined, 502);
		await press('Save');
		await findAlert(NO_ANSWER);
		await settle();

		await rewrite('70.35', '70.36');
		await settle();
		expect(screen.queryByRole('alert')).toBeNull();
		await wait(1500);
		expect(said(NO_ANSWER)).toBe(0);
	});

	it('stays when it is still true, because the transaction is gone', async () => {
		const id = await openStore();
		await rewrite('62.10', '70.35');
		transactions.drop(id);
		await press('Save');
		await findAlert("isn't in your books any more");
		await settle();

		await undo();
		await wait(1500);
		expect(screen.getByRole('button', { name: 'Close' })).toBeInTheDocument();
		await findAlert("isn't in your books any more");
	});
});

describe('an account whose line break was deleted', () => {
	const FOOD = 'Expenses:Food:Groceries';
	const LINE = `    ${FOOD}  62.10 USD`;
	const said = (why: string) => textOf(document.body).split(why).length - 1;
	const pressDelete = () => {
		goToEndOf(editor(), 1);
		return fireEvent.keyDown(editor(), { key: 'Delete', keyCode: 46 });
	};

	it.each([
		{
			how: 'Delete at the end of the first line',
			comment: '',
			by: 'the payee' as const,
			join: pressDelete
		},
		{
			how: 'Backspace at the start of the second',
			comment: '',
			by: 'the payee' as const,
			join: () => {
				select(editor(), LINE, 0);
				return fireEvent.keyDown(editor(), { key: 'Backspace', keyCode: 8 });
			}
		},
		{
			how: 'Delete behind a comment',
			comment: '  ; for the party',
			by: 'a comment' as const,
			join: pressDelete
		}
	])('is a mistake like any other, and is not saved: $how', async ({ comment, by, join }) => {
		const id = await openStore('! ', comment);
		const before = inBooks(id);
		const why = swallowed(FOOD, by);
		await join();
		const typed = written();
		const [first, ...others] = typed.split('\n');
		expect(others).toHaveLength(1);
		expect(first).toBe(`2026-12-05 ! Big Store${comment}${LINE}`);
		expect(said(why), 'not while someone is typing').toBe(0);

		await waitFor(() => expect(said(why)).toBe(1), { timeout: 3000 });
		expect(underlinedIn(editor()).trim(), 'the line it is in').toBe(first);
		expect(labels(), 'nothing says that it still counts').toEqual({ 2: CARD });

		await press('Save');
		await findAlert(why);
		await wait(1300);
		expect(said(why), 'once').toBe(1);
		expect(written(), 'the row stays open with it').toBe(typed);
		expect(inBooks(id)).toBe(before);

		await fireEvent.keyDown(editor(), { key: 'z', ctrlKey: true });
		expect(written()).toBe(before);
		await waitFor(() => expect(labels()[2]).toBe(GROCERIES));
	});
});

describe('the keyboard in a text', () => {
	it.each([
		{ what: 'Ctrl+Enter', keys: { ctrlKey: true } },
		{ what: 'Cmd+Enter', keys: { metaKey: true } }
	])('saves with $what', async ({ keys }) => {
		const id = await openStore();
		await rewrite('62.10', '70.35');
		const typed = written();
		await fireEvent.keyDown(editor(), { key: 'Enter', ...keys });

		await waitFor(() => expect(inBooks(id)).toBe(typed));
		expect(backend.sent).toHaveLength(1);
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it.each([
		{ what: 'Tab', shiftKey: false },
		{ what: 'Shift+Tab', shiftKey: true }
	])('leaves it with $what, as any other field', async ({ shiftKey }) => {
		await openStore();
		await rewrite('62.10', '70.35');
		const typed = written();
		const isLeft = await fireEvent.keyDown(editor(), { key: 'Tab', shiftKey });

		expect(isLeft, 'the browser moves the focus').toBe(true);
		expect(written()).toBe(typed);
	});

	it('takes back what was typed, and nothing that was there before', async () => {
		const id = await openStore();
		await rewrite('62.10', '70.35');
		for (let count = 0; count < 3; count++) {
			await fireEvent.keyDown(editor(), { key: 'z', ctrlKey: true });
			expect(written()).toBe(inBooks(id));
		}
	});

	it('does not bring back a text that another change has replaced', async () => {
		const id = await openStore();
		await choose(picker(STORE), 'Household');
		await waitFor(() => expect(inBooks(id)).toContain('Expenses:Household'));
		await waitFor(() => expect(written()).toBe(inBooks(id)));

		await fireEvent.keyDown(editor(), { key: 'z', ctrlKey: true });
		expect(written()).toBe(inBooks(id));
	});

	it('neither corrects nor capitalizes on a phone', async () => {
		await openStore();
		expect(editor()).toHaveAttribute('autocorrect', 'off');
		expect(editor()).toHaveAttribute('autocapitalize', 'off');
		expect(editor()).toHaveAttribute('spellcheck', 'false');
	});
});
