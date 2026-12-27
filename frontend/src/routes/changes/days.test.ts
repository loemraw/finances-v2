import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	address,
	backend,
	changes,
	choose,
	expectAmount,
	field,
	hrefOf,
	open,
	rowOf,
	settle,
	textOf,
	transactions
} from '../accounts/testing/harness';
import { outsideBooks } from '../transactions/testing/fake-transactions';
import { dayAfter, MOST_DAYS, worth, type Later, type Since } from './testing/fake-changes';
import {
	addTwoDays,
	asked,
	askedChange,
	CHECKING,
	chooseSince,
	drawing,
	expectDrawable,
	from,
	hasTable,
	ofField,
	openChanges,
	otherDay,
	pickDay,
	said,
	table,
	TODAY,
	TWO_DAYS_AGO
} from './testing/helpers';

const LINE = 'Net worth from Nov 24 to Dec 24';

/** A month whose first, last, highest and lowest day all differ. */
function addMonth(): void {
	addTwoDays();
	changes.on('2026-11-24', { end: worth('310200.5') });
	for (let day = 1; day < 30; day++) {
		changes.on(dayAfter('2026-11-24', day), { end: worth(String(320000 + day)) });
	}
	changes.on('2026-12-05', { end: worth('298765.43') });
	changes.on('2026-12-15', {
		...{ end: worth('341000.25'), change: '1250.4', money: '1500', prices: '-249.6' },
		largest: { kind: 'income', name: 'Income:Salary', effect: '1500' }
	});
	changes.on('2026-12-16', {
		...{ end: worth('340000'), change: '-1000.25', money: '-1000.75', prices: '0.5' },
		largest: { kind: 'spending', name: 'Expenses:Food:Groceries', effect: '-96.4' }
	});
	changes.on(TODAY, { end: worth('325986.19') });
}

/** Follows a link, as with the mouse. */
async function follow(link: HTMLElement): Promise<void> {
	expect(link).toHaveAttribute('href');
	await open(hrefOf(link)!);
	await settle();
}

describe('the net worth over time', () => {
	it('is a line over at least a month, with its most important values in words', async () => {
		addMonth();
		await openChanges();

		const line = drawing(LINE);
		for (const amount of ['$310,200.50', '$325,986.19', '$341,000.25', '$298,765.43']) {
			expect(line).toHaveAccessibleDescription(expect.stringContaining(amount));
		}
		expectDrawable();
	});

	it.each([
		['Yesterday', LINE],
		['A week ago', LINE],
		['3 months ago', 'Net worth from Sep 24 to Dec 24'],
		['A year ago', 'Net worth from Dec 24, 2025 to Dec 24']
	])('goes over the period that was chosen, but at least a month: %s', async (since, name) => {
		addMonth();
		await openChanges();
		await chooseSince(since);
		expect(drawing(new RegExp(`^${name}(, 2026)?$`))).toBeVisible();
	});

	it('shows the last days of a period that is longer than it can show', async () => {
		addMonth();
		await openChanges();
		await pickDay(await otherDay(), '2023-12-24');

		const first = dayAfter(TODAY, 1 - MOST_DAYS);
		expect(first).toBe('2025-12-20');
		expect(drawing(/^Net worth from Dec 20, 2025 to Dec 24(, 2026)?$/)).toBeVisible();
	});

	it('asks what changed on a day that is chosen in it', async () => {
		addMonth();
		changes.between('2026-12-14', '2026-12-15', from('339749.85', '1250.4', '341000.25'));
		await openChanges();
		const link = within(drawing(LINE)).getByRole('link', { name: 'Dec 15, $341,000.25' });
		await follow(link);

		expect(askedChange()).toEqual({ from: '2026-12-14', to: '2026-12-15' });
		expectAmount(said(), '+$1,250.40');
		expect(field('Until')).toHaveValue('2026-12-15');
	});

	it('is no obstacle for someone who uses the Tab key', async () => {
		addMonth();
		await openChanges();
		const links = within(drawing(LINE)).getAllByRole('link');
		expect(links.length).toBeGreaterThanOrEqual(30);
		for (const link of links) expect(link).toHaveAttribute('tabindex', '-1');
	});

	it('leaves out a day without a price, rather than drawing it as nothing', async () => {
		addMonth();
		backend.addAsset('XAU', 'Gold');
		changes.on('2026-12-05', { end: worth(null, ['XAU']) });
		await openChanges();

		const line = drawing(LINE);
		expect(line).not.toHaveAccessibleDescription(expect.stringMatching(/\$0\.00|null|NaN/));
		expect(line).toHaveAccessibleDescription(expect.stringContaining('$310,200.50'));
		expect(within(line).queryByRole('link', { name: /^Dec 5, \$/ })).toBeNull();
		expectDrawable();
	});

	it('can be drawn when nothing changed', async () => {
		addTwoDays();
		await openChanges();
		expect(drawing(LINE)).toHaveAccessibleDescription(expect.stringContaining('$1,000.00'));
		expectDrawable();
	});

	it('is about the account that was chosen', async () => {
		addMonth();
		changes.on(TODAY, { end: worth('77.7') }, CHECKING);
		await openChanges();
		await choose(ofField(), 'Checking');
		await settle();

		const line = drawing('Checking from Nov 24 to Dec 24');
		expect(line).toHaveAccessibleDescription(expect.stringContaining('$77.70'));
		expect(asked('/api/changes/days')).toMatchObject({ to: TODAY, account: CHECKING });
	});
});

describe('day by day', () => {
	const words = (day: string) => textOf(rowOf(table('Day by day'), day));

	it('lists 30 days, the latest first, with what each came to and its largest reason', async () => {
		addMonth();
		await openChanges();

		const rows = within(table('Day by day'))
			.getAllByRole('row')
			.map((row) => /(Nov|Dec) \d+/.exec(textOf(row))?.[0])
			.filter(Boolean);
		expect(rows).toHaveLength(30);
		expect(rows[0]).toBe('Dec 24');
		expect(rows.at(-1)).toBe('Nov 25');

		for (const amount of ['+$1,250.40', '+$1,500.00', '−$249.60']) {
			expectAmount(words('Dec 15'), amount);
		}
		expect(words('Dec 15')).toContain('Salary');
		for (const amount of ['−$1,000.25', '−$1,000.75', '+$0.50', '−$96.40']) {
			expectAmount(words('Dec 16'), amount);
		}
		expect(words('Dec 16')).toContain('Groceries');
		expect(textOf(table('Day by day'))).not.toMatch(/Income:|Expenses:|null|not explained/i);
		expect(words('Dec 20'), 'a day on which nothing happened').not.toMatch(/[+−]\s?\$/);
	});

	it.each([
		['price', 'VTI', /VTI|Total Market Fund/],
		['unexplained', 'Equity:Unexplained changes', /Unexplained changes/],
		['added', 'Equity:Opening balances', /Added accounts/],
		['account', 'Assets:Ally Bank:Savings', /Savings/]
	] as const)('calls the largest reason by its own name: %s', async (kind, name, says) => {
		addMonth();
		const largest = { kind, name, effect: '-12.5' };
		changes.on('2026-12-15', { change: '-12.5', money: '-12.5', largest });
		await openChanges();
		expect(words('Dec 15')).toMatch(says);
		expect(words('Dec 15')).not.toMatch(/Equity:|Assets:/);
	});

	it('takes every figure of a day from the server, and says what is not explained', async () => {
		addMonth();
		changes.on('2026-12-15', { change: '9.99', money: '3', prices: '4', not_explained: '-0.55' });
		changes.on('2026-12-16', { change: '9.99', money: '3', prices: '4', not_explained: '0.004' });
		await openChanges();

		for (const day of ['Dec 15', 'Dec 16']) {
			for (const amount of ['+$9.99', '+$3.00', '+$4.00']) expectAmount(words(day), amount);
			expect(words(day)).not.toMatch(/7\.00|2\.99/);
		}
		expect(words('Dec 15')).toMatch(/not explained/i);
		expectAmount(words('Dec 15'), '−$0.55');
		expect(words('Dec 16')).not.toMatch(/not explained/i);
	});

	it('opens each day, and Back leads to where one was', async () => {
		addMonth();
		changes.between('2026-12-14', '2026-12-15', from('339749.85', '1250.4', '341000.25'));
		await openChanges();
		const start = address();
		await follow(within(rowOf(table('Day by day'), 'Dec 15')).getByRole('link'));

		expect(askedChange()).toEqual({ from: '2026-12-14', to: '2026-12-15' });
		expectAmount(said(), '+$1,250.40');
		await open(start);
		await settle();
		expectAmount(said(), '+$346.07');
	});

	it('ends at "Until", and keeps the account when a day is opened', async () => {
		addMonth();
		await openChanges();
		await choose(ofField(), 'Checking');
		await settle();
		await pickDay(field('Until'), '2026-12-20');

		expect(asked('/api/changes/days')).toMatchObject({ to: '2026-12-20', account: CHECKING });
		expect(within(table('Day by day')).queryAllByRole('row', { name: /Dec 2[1-4]/ })).toEqual([]);
		await follow(within(rowOf(table('Day by day'), 'Dec 15')).getByRole('link'));
		const expected = { from: '2026-12-14', to: '2026-12-15', account: CHECKING };
		expect(askedChange()).toEqual(expected);
	});

	it('says why it could not be loaded, and what changed is there all the same', async () => {
		addMonth();
		backend.failAll('GET', /\/changes\/days/, 'The disk is full');
		await openChanges();

		await waitFor(() => expect(said()).toContain('The disk is full'));
		expectAmount(said(), '+$346.07');
		expect(table('Money')).toBeVisible();
		expect(hasTable('Day by day')).toBe(false);
	});
});

describe('what changed since', () => {
	/** A purchase, which isn't in the books anymore if it was deleted. */
	function add(payee: string, since: Since['since'] = 'added'): Since {
		const entry = `2026-12-20 * ${payee}\n    Expenses:Food  19.41 USD\n    ${CHECKING}`;
		const it =
			since === 'deleted' ? outsideBooks(entry) : transactions.get(transactions.add(entry));
		return { ...it, since };
	}
	const later = (says: Partial<Later>): Later => ({
		...{ said: '325640.12', says: '325581.69', effect: '-58.43', others: '0', transactions: [] },
		...says
	});

	/** What opens the list: the first one there is around the sentence. */
	function opener(): HTMLElement {
		const openers = 'summary, button[aria-expanded]';
		const isAbout = (element: Element) => textOf(element).includes('the books said');
		let around = [...document.body.querySelectorAll('*')].filter(isAbout).at(-1) ?? null;
		while (around && !around.querySelector(openers)) around = around.parentElement;
		const found = around?.querySelector<HTMLElement>(openers);
		expect(found?.closest('details, section, div'), 'what opens the list').toBeDefined();
		return found!;
	}

	/** The words that can be seen, without those in something closed. */
	const isShown = (words: string) =>
		screen
			.queryAllByText((_, element) => element?.children.length === 0, { exact: false })
			.some((element) => {
				if (!element.textContent?.includes(words)) return false;
				const closed = element.closest('details:not([open])');
				return closed === null || element.closest('summary') !== null;
			});

	const PAYEES = ['Corner Market', 'Gas Station', 'Bakery'];

	/** What the open list says about a payee, and nothing about another one or above it. */
	function listedAs(payee: string): string {
		const others = [...PAYEES.filter((one) => one !== payee), 'the books said'];
		let found = [...document.body.querySelectorAll('*')]
			.filter((element) => textOf(element).includes(payee))
			.at(-1);
		expect(found, payee).toBeDefined();
		const isItsOwn = (element: Element | null | undefined) =>
			element != null && !others.some((words) => textOf(element).includes(words));
		while (isItsOwn(found?.parentElement)) found = found!.parentElement!;
		return textOf(found!);
	}

	/** Which of the three it says, each at most once. */
	const happened = (words: string) => [
		...new Set((words.match(/\b(added|changed|deleted)\b/gi) ?? []).map((one) => one.toLowerCase()))
	];

	it('says what the books said then, and opens to list what changed', async () => {
		addTwoDays();
		const gone = add('Bakery', 'deleted');
		changes.changedSince(
			TWO_DAYS_AGO,
			later({ transactions: [add('Corner Market'), add('Gas Station', 'changed'), gone] })
		);
		await openChanges();

		expect(asked('/api/changes/later')).toEqual({ day: TWO_DAYS_AGO });
		expect(said()).toMatch(/On Dec 22, the books said \$325,640\.12/);
		expect(said()).toMatch(
			/Since then, 3 transactions from before were added, changed or deleted, −\$58\.43/
		);
		expect(said(), 'a deleted one never came in').not.toMatch(/came in/i);
		expect(isShown('Corner Market')).toBe(false);

		await fireEvent.click(opener());
		await settle();
		for (const payee of PAYEES) expect(isShown(payee), payee).toBe(true);
		expect(happened(listedAs('Corner Market'))).toEqual(['added']);
		expect(happened(listedAs('Gas Station'))).toEqual(['changed']);
		expect(happened(listedAs('Bakery'))).toEqual(['deleted']);
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it.each(['added', 'changed', 'deleted'] as const)(
		'says it for one transaction that was %s, with a plus sign for more',
		async (since) => {
			addTwoDays();
			const transactions = [add('Bakery', since)];
			changes.changedSince(TWO_DAYS_AGO, later({ effect: '19.41', transactions }));
			await openChanges();

			// It may say which it was right away, or that it's one of the three.
			const words = `(added, changed or deleted|${since})`;
			const sentence = `Since then, 1 transaction from before was ${words}, \\+\\$19\\.41`;
			expect(said()).toMatch(new RegExp(sentence));
			await fireEvent.click(opener());
			await settle();
			expect(happened(listedAs('Bakery'))).toEqual([since]);
		}
	);

	it('says what is not from transactions, such as a price, also when that is all', async () => {
		addTwoDays();
		changes.changedSince(TWO_DAYS_AGO, later({ effect: '0', others: '7.25' }));
		await openChanges();
		expect(said()).toMatch(/On Dec 22, the books said \$325,640\.12/);
		expectAmount(said(), '+$7.25');
		expect(said()).not.toMatch(/\b0 transactions|[+−]?\$0\.00/);
	});

	it('takes its figures from the server, and names both kinds', async () => {
		addTwoDays();
		changes.changedSince(
			TWO_DAYS_AGO,
			later({ others: '7.25', transactions: [add('Corner Market')] })
		);
		await openChanges();
		for (const amount of ['−$58.43', '+$7.25']) expectAmount(said(), amount);
		expect(said()).not.toMatch(/51\.18|19\.41/);
	});

	it('says nothing when the books say the same as then', async () => {
		addTwoDays();
		await openChanges();
		expect(asked('/api/changes/later')).toEqual({ day: TWO_DAYS_AGO });
		expect(said()).not.toMatch(/the books said|from before/i);
	});

	it('does not hold up the page', async () => {
		addTwoDays();
		changes.changedSince(TWO_DAYS_AGO, later({ transactions: [add('Corner Market')] }));
		const release = backend.hold('GET', /changes\/later/);
		await openChanges();

		expectAmount(said(), '+$346.07');
		expect(table('Money')).toBeVisible();
		expect(table('Day by day')).toBeVisible();
		release();
		await waitFor(() => expect(said()).toContain('the books said'));
	});

	it('is no failure of the page when it fails, and says why', async () => {
		addTwoDays();
		backend.failAll('GET', /changes\/later/, 'The disk is full');
		await openChanges();

		await waitFor(() => expect(said()).toContain('The disk is full'));
		expectAmount(said(), '+$346.07');
		expect(table('Money')).toBeVisible();
		expect(table('Day by day')).toBeVisible();
	});

	it('is about the day that is shown, also when the answer for another one is late', async () => {
		addTwoDays();
		changes.changedSince(TWO_DAYS_AGO, later({ transactions: [add('Corner Market')] }));
		const release = backend.hold('GET', /changes\/later\?day=2026-12-22/);
		await openChanges();
		await chooseSince('A week ago');
		expect(asked('/api/changes/later')).toEqual({ day: '2026-12-17' });
		release();
		await settle();
		expect(said()).not.toMatch(/the books said|58\.43/);
	});

	it('goes away when another day is chosen', async () => {
		addTwoDays();
		changes.changedSince(TWO_DAYS_AGO, later({ transactions: [add('Corner Market')] }));
		await openChanges();
		expect(said()).toContain('the books said');
		await chooseSince('A week ago');
		expect(said()).not.toContain('the books said');
	});

	it('is only about the net worth', async () => {
		addTwoDays();
		changes.changedSince(TWO_DAYS_AGO, later({ transactions: [add('Corner Market')] }));
		await openChanges();
		backend.reads.length = 0;
		await choose(ofField(), 'Checking');
		await settle();
		expect(asked('/api/changes/later')).toBeUndefined();
		expect(said()).not.toContain('the books said');
	});
});
