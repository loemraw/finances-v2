import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	address,
	backend,
	changes,
	choose,
	expectAmount,
	field,
	findAlert,
	follow,
	goBack,
	hrefOf,
	press,
	settle,
	textOf,
	transactions
} from '../accounts/testing/harness';
import { outsideBooks } from '../transactions/testing/fake-transactions';
import { listed } from '../transactions/testing/helpers';
import { dayAfter, MOST_DAYS, worth, type Later, type Since } from './testing/fake-changes';
import {
	addTwoDays,
	asked,
	askedChange,
	CHECKING,
	choosePeriod,
	customFrom,
	drawing,
	expectDrawable,
	from,
	openChanges,
	openTwoDays,
	periodField,
	pickDay,
	said,
	table,
	TODAY,
	TWO_DAYS_AGO,
	viewField
} from './testing/helpers';

const MONTH_START = '2026-11-24';
const MONTH = /Net worth.*Nov 24.*Dec 24/;
const chart = (name: RegExp = MONTH) => drawing(name);

function dayLink(date: string, graph = chart()): HTMLElement {
	return within(graph).getByRole('link', { name: new RegExp(`^${date}\\b`) });
}

/** A month whose first, last, highest and lowest day all differ. */
function addMonth(): void {
	addTwoDays();
	changes.between(MONTH_START, TODAY, from('310200.50', '15785.69', '325986.19'));
	changes.on(MONTH_START, { end: worth('310200.50') });
	for (let day = 1; day < 30; day++) {
		changes.on(dayAfter(MONTH_START, day), { end: worth(String(320000 + day)) });
	}
	changes.on('2026-12-05', { end: worth('298765.43') });
	changes.on('2026-12-15', { end: worth('341000.25') });
	changes.on('2026-12-16', { end: worth('340000') });
	changes.on(TODAY, { end: worth('325986.19') });
}

describe('the net worth over time', () => {
	it('fits the default report and describes its endpoints and extrema', async () => {
		addMonth();
		await openChanges();

		expect(screen.getByRole('heading', { level: 1, name: 'What changed' })).toBeVisible();
		expect(askedChange()).toEqual({ from: MONTH_START, to: TODAY });
		expect(viewField()).toHaveDisplayValue('Net worth');
		expect(periodField()).toHaveDisplayValue('30 days');
		expect(field('Ending')).toHaveValue(TODAY);
		expectAmount(said(), '+$15,785.69');

		for (const amount of ['$310,200.50', '$325,986.19', '$341,000.25', '$298,765.43']) {
			expect(chart()).toHaveAccessibleDescription(expect.stringContaining(amount));
		}
		expectDrawable();
	});

	it('has one chart without a Day by day table', async () => {
		addMonth();
		await openChanges();

		expect(chart()).toBeVisible();
		expect(screen.queryByRole('table', { name: 'Day by day' })).toBeNull();
	});

	it.each([
		['1 day', /Net worth.*Dec 23.*Dec 24/],
		['1 week', /Net worth.*Dec 17.*Dec 24/],
		['3 months', /Net worth.*Sep 24.*Dec 24/],
		['1 year', /Net worth.*Dec 24, 2025.*Dec 24/]
	] as const)('fits exactly the boundaries of %s', async (period, name) => {
		addMonth();
		await openChanges();
		await choosePeriod(period);

		const graph = chart(name);
		expect(graph).toBeVisible();
		if (period === '1 day') {
			expect(within(graph).getAllByRole('link')).toHaveLength(2);
			expect(dayLink('Dec 23', graph)).toBeInTheDocument();
			expect(dayLink('Dec 24', graph)).toBeInTheDocument();
		}
	});

	it('refits to both Custom dates after editing a date', async () => {
		addMonth();
		await openChanges();
		await pickDay(await customFrom(), '2026-12-12');
		await pickDay(field('To'), '2026-12-15');

		const graph = chart(/Net worth.*Dec 12.*Dec 15/);
		expect(graph).toBeVisible();
		expect(dayLink('Dec 12', graph)).toBeInTheDocument();
		expect(dayLink('Dec 15', graph)).toBeInTheDocument();
		expect(within(graph).queryByRole('link', { name: /^Dec 16\b/ })).toBeNull();
	});

	it('includes both ends of a multi-year selection within the API request limit', async () => {
		addMonth();
		const start = '2023-12-24';
		changes.on(start, { end: worth('183920.03') });
		changes.between(start, TODAY, from('183920.03', '142066.16', '325986.19'));
		await openChanges();
		backend.reads.length = 0;
		await pickDay(await customFrom(), start);

		expect(askedChange()).toEqual({ from: start, to: TODAY });
		expectAmount(said(), '+$142,066.16');
		const graph = chart(/Net worth.*Dec 24, 2023.*Dec 24/);
		expect(graph).toHaveAccessibleDescription(expect.stringContaining('$183,920.03'));
		expect(graph).toHaveAccessibleDescription(expect.stringContaining('$325,986.19'));

		const requests = backend.reads
			.filter((read) => read.startsWith('/api/changes/days?'))
			.map((read) => new URLSearchParams(read.split('?')[1]));
		expect(requests.length).toBeGreaterThan(0);
		expect(requests.length).toBeLessThanOrEqual(Math.ceil(1097 / MOST_DAYS) * 2);
		for (const query of requests) {
			expect(Number(query.get('days'))).toBeGreaterThan(0);
			expect(Number(query.get('days'))).toBeLessThanOrEqual(MOST_DAYS);
		}
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('opens a day with a real link, keeps the window and supports Back', async () => {
		addMonth();
		changes.between('2026-12-14', '2026-12-15', from('339749.85', '1250.4', '341000.25'));
		changes.between('2026-12-15', '2026-12-16', from('341000.25', '-1000.25', '340000'));
		await openChanges();
		const original = address();
		const link = dayLink('Dec 15');
		expect(link).toHaveAccessibleName(/Dec 15.*\$341,000\.25/);
		const url = new URL(hrefOf(link)!, 'http://localhost');
		expect(url.pathname).toBe('/changes');
		expect(url.searchParams.get('since')).toBe('2026-12-14');
		expect(url.searchParams.get('until')).toBe('2026-12-15');

		await follow(link);
		expect(askedChange()).toEqual({ from: '2026-12-14', to: '2026-12-15' });
		expectAmount(said(), '+$1,250.40');
		expect(periodField()).toHaveDisplayValue('1 day');
		expect(field('Ending')).toHaveValue('2026-12-15');

		await follow(dayLink('Dec 16'));
		expect(askedChange()).toEqual({ from: '2026-12-15', to: '2026-12-16' });
		expectAmount(said(), '−$1,000.25');

		await goBack();
		expectAmount(said(), '+$1,250.40');
		await goBack();
		expect(address()).toBe(original);
		expectAmount(said(), '+$15,785.69');
	});

	it('offers a single Tab stop for inspecting dates by arrow key and selecting one with Enter', async () => {
		addMonth();
		await openChanges();
		await choosePeriod('1 week');

		const graph = chart(/Net worth.*Dec 17.*Dec 24/);
		const controls = ['Earlier', 'Later', 'Zoom out', 'Zoom in', 'Fit selection'].map((name) =>
			screen.getByRole('button', { name })
		);
		const focusable = [
			graph,
			...graph.querySelectorAll<HTMLElement>('a[href], button, input, select, textarea, [tabindex]')
		].filter((element) => element.tabIndex >= 0 && !controls.includes(element));
		expect(focusable).toHaveLength(1);
		const [inspect] = focusable;
		inspect!.focus();
		expect(inspect).toHaveFocus();

		const before = address();
		for (let step = 0; step < 8; step++) await fireEvent.keyDown(inspect!, { key: 'ArrowRight' });
		await fireEvent.keyDown(inspect!, { key: 'ArrowLeft' });
		expect(address()).toBe(before);
		expect(textOf(document.body)).toMatch(/Dec 23.*\$320,029\.00/);
		await fireEvent.keyDown(inspect!, { key: 'Enter' });
		await settle();

		expect(askedChange()).toEqual({ from: '2026-12-22', to: '2026-12-23' });
		expect(field('Ending')).toHaveValue('2026-12-23');
		expect(periodField()).toHaveDisplayValue('1 day');
		expect(document.activeElement).not.toBe(document.body);
	});

	it('represents a missing value as No price and can still open that day', async () => {
		addMonth();
		backend.addAsset('XAU', 'Gold');
		changes.on('2026-12-05', { end: worth(null, ['XAU']) });
		await openChanges();

		const graph = chart();
		expect(graph).not.toHaveAccessibleDescription(expect.stringMatching(/\$0\.00|null|NaN/));
		expect(graph).toHaveAccessibleDescription(expect.stringContaining('$310,200.50'));
		const link = dayLink('Dec 5', graph);
		expect(link).toHaveAccessibleName(/Dec 5.*No price/i);
		expectDrawable();

		await follow(link);
		expect(askedChange()).toEqual({ from: '2026-12-04', to: '2026-12-05' });
	});

	it('can be drawn when nothing changed', async () => {
		addTwoDays();
		await openChanges();
		expect(chart()).toHaveAccessibleDescription(expect.stringContaining('$1,000.00'));
		expectDrawable();
	});

	it('shows the chosen account, and preserves it when a day is opened', async () => {
		addMonth();
		changes.on('2026-12-20', { end: worth('77.7') }, CHECKING);
		await openChanges();
		await choose(viewField(), 'Checking');
		await settle();
		await pickDay(field('Ending'), '2026-12-20');

		const graph = chart(/Checking.*Nov 20.*Dec 20/);
		expect(graph).toHaveAccessibleDescription(expect.stringContaining('$77.70'));
		expect(asked('/api/changes/days')).toMatchObject({ to: '2026-12-20', account: CHECKING });
		expect(within(graph).queryByRole('link', { name: /^Dec 24\b/ })).toBeNull();
		await follow(dayLink('Dec 15', graph));
		expect(askedChange()).toEqual({
			from: '2026-12-14',
			to: '2026-12-15',
			account: CHECKING
		});
		expect(viewField()).toHaveDisplayValue('Checking');
	});

	it('pans, zooms and fits without changing the address or report', async () => {
		addMonth();
		changes.on('2026-11-23', { end: worth('351234.56') });
		await openChanges();
		const before = address();
		const report = askedChange();

		await press('Earlier');
		await settle();
		const earlier = chart(/Net worth.*(?:Oct|Nov).*Dec/);
		expect(within(earlier).queryByRole('link', { name: /^Dec 24\b/ })).toBeNull();
		expect(earlier).toHaveAccessibleDescription(expect.stringContaining('$351,234.56'));
		await press('Later');
		await settle();
		expect(chart()).toBeVisible();

		await press('Zoom out');
		await settle();
		const expanded = chart(/Net worth.*(?:Oct|Nov).*Dec 24/);
		expect(expanded).toHaveAccessibleDescription(expect.stringContaining('$351,234.56'));
		const expandedDates = within(expanded).getAllByRole('link').length;
		expect(expandedDates).toBeGreaterThan(31);
		await press('Zoom in');
		await settle();
		const narrower = chart(/Net worth.*(?:Oct|Nov).*Dec/);
		expect(within(narrower).getAllByRole('link').length).toBeLessThan(expandedDates);

		await press('Fit selection');
		await settle();
		expect(chart()).toBeVisible();
		expect(chart()).not.toHaveAccessibleDescription(expect.stringContaining('$351,234.56'));
		expect(address()).toBe(before);
		expect(askedChange()).toEqual(report);
		expectAmount(said(), '+$15,785.69');
		expect(field('Ending')).toHaveValue(TODAY);
	});

	it('does not browse past the books’ today even when the browser is a day ahead', async () => {
		addMonth();
		backend.serverDay = '2026-12-23';
		await openChanges();
		await press('Zoom out');
		await settle();
		const later = screen.getByRole('button', { name: 'Later' });
		if (!later.hasAttribute('disabled')) await fireEvent.click(later);
		await settle();

		const graph = chart(/Net worth.*(?:Oct|Nov).*Dec 23/);
		expect(within(graph).queryByRole('link', { name: /^Dec 24\b/ })).toBeNull();
		expect(askedChange()).toEqual({ from: '2026-11-23', to: '2026-12-23' });
		expect(field('Ending')).toHaveValue('2026-12-23');
	});

	it('keeps the report usable when the chart fails and retries the chart', async () => {
		addMonth();
		const stop = backend.failAll('GET', /\/api\/changes\/days/, 'The disk is full');
		await openChanges();

		await findAlert('The disk is full');
		expectAmount(said(), '+$15,785.69');
		expect(field('Ending')).toBeEnabled();

		stop();
		await press('Try again');
		await waitFor(() => expect(chart()).toBeVisible());
		expect(screen.queryByRole('alert')).toBeNull();
		expectAmount(said(), '+$15,785.69');
	});

	it('keeps the newest chart when an older answer takes longer', async () => {
		addTwoDays();
		changes.on('2026-11-10', { end: worth('9876.54') });
		changes.on('2026-12-10', { end: worth('1234.56') });
		await openTwoDays();
		const release = backend.hold('GET', /\/api\/changes\/days\?.*\bto=2026-11-10\b/);
		await pickDay(field('Ending'), '2026-11-10');
		expect(asked('/api/changes/days')).toMatchObject({ to: '2026-11-10' });
		await pickDay(field('Ending'), '2026-12-10');
		const newest = /Net worth.*Dec 8.*Dec 10/;
		expect(chart(newest)).toHaveAccessibleDescription(expect.stringContaining('$1,234.56'));

		release();
		await settle();
		expect(chart(newest)).toHaveAccessibleDescription(expect.stringContaining('$1,234.56'));
		expect(chart(newest)).not.toHaveAccessibleDescription(expect.stringContaining('$9,876.54'));
	});
});

describe('what changed afterwards', () => {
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
		await openTwoDays();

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

	/** The line at the top that leads to it. */
	const lead = () => {
		const name = /^The books said \$325,640\.12 for Dec 22 at the time/;
		const [found, ...others] = [
			...screen.queryAllByRole('link', { name }),
			...screen.queryAllByRole('button', { name })
		];
		expect(others).toEqual([]);
		return found;
	};
	const hasLead = () => /at the time/i.test(textOf(document.body));

	it('is called "Changed afterwards", independently of the period', async () => {
		addTwoDays();
		changes.changedSince(TWO_DAYS_AGO, later({ transactions: [add('Corner Market')] }));
		await openTwoDays();
		expect(screen.getByRole('region', { name: 'Changed afterwards' })).toHaveTextContent(
			'the books said $325,640.12'
		);
		expect(screen.getByRole('heading', { name: 'Changed afterwards' })).toBeVisible();
		await fireEvent.click(opener());
		await settle();
		const names = [...document.querySelectorAll('[aria-label]')].map((one) => one.ariaLabel);
		expect([textOf(document.body), ...names].join()).not.toMatch(/what changed since/i);
	});

	it.each([
		{ what: 'transactions', says: () => ({ transactions: [add('Corner Market')] }) },
		{ what: 'something else', says: () => ({ effect: '0', others: '-58.43' }) }
	])('is what a line next to the figures leads to, also for $what', async ({ says }) => {
		addTwoDays();
		changes.changedSince(TWO_DAYS_AGO, later(says()));
		await openTwoDays();

		const link = lead();
		expect(link, 'the line').toBeDefined();
		const isBefore = (element: Element) =>
			Boolean(link!.compareDocumentPosition(element) & Node.DOCUMENT_POSITION_FOLLOWING);
		expect(isBefore(chart(/Net worth.*Dec 22.*Dec 24/)), 'it is above the line that is drawn').toBe(
			true
		);
		const answer = screen.getAllByText(/Dec 22.*Dec 24/).filter((one) => !isBefore(one));
		expect(answer.length, 'it is below the figure').toBeGreaterThan(0);

		await follow(link!);
		const section = screen.getByRole('region', { name: 'Changed afterwards' });
		const { hash } = new URL(link!.getAttribute('href') ?? '', 'http://localhost');
		const target = hash ? document.getElementById(hash.slice(1)) : document.activeElement;
		expect(section.contains(target), 'it leads to "Changed afterwards"').toBe(true);
	});

	it.each([
		{ what: 'the books say the same', arrange: () => () => {} },
		{
			what: 'that could not be found out',
			arrange: () => backend.failAll('GET', /changes\/later/, 'The disk is full')
		},
		{
			what: 'it is not known yet',
			arrange: () => backend.hold('GET', /changes\/later/)
		}
	])('has no line at the top when $what', async ({ arrange }) => {
		addTwoDays();
		const release = arrange();
		await openTwoDays();
		expect(hasLead()).toBe(false);
		expectAmount(said(), '+$346.07');
		release();
	});

	it('has no line at the top for another day or for one account', async () => {
		addTwoDays();
		changes.changedSince(TWO_DAYS_AGO, later({ transactions: [add('Corner Market')] }));
		await openTwoDays();
		expect(hasLead()).toBe(true);
		const release = backend.hold('GET', /changes\/later\?day=2026-12-17/);
		await choosePeriod('1 week');
		expect(hasLead(), 'before the answer for that day').toBe(false);
		release();
		await settle();
		expect(hasLead()).toBe(false);
		await choosePeriod('2 days');
		expect(hasLead()).toBe(true);
		await choose(viewField(), 'Checking');
		await settle();
		expect(hasLead()).toBe(false);
	});

	it.each(['Corner Market', 'Gas Station'])(
		'links each transaction that is still there to itself: %s',
		async (payee) => {
			addTwoDays();
			const gone = add('Bakery', 'deleted');
			changes.changedSince(
				TWO_DAYS_AGO,
				later({ transactions: [add('Corner Market'), add('Gas Station', 'changed'), gone] })
			);
			await openTwoDays();
			await fireEvent.click(opener());
			await settle();

			const section = screen.getByRole('region', { name: 'Changed afterwards' });
			const linkOf = (name: string) =>
				within(section).queryAllByRole('link', { name: new RegExp(name) });
			expect(isShown('Bakery')).toBe(true);
			expect(linkOf('Bakery'), 'a deleted one leads nowhere').toEqual([]);
			expect(linkOf(payee)).toHaveLength(1);

			await follow(linkOf(payee)[0]!);
			await screen.findByRole('table', { name: 'Transactions' });
			expect(listed()).toEqual([`${payee}, Dec 20`]);
		}
	);

	it.each(['added', 'changed', 'deleted'] as const)(
		'says it for one transaction that was %s, with a plus sign for more',
		async (since) => {
			addTwoDays();
			const transactions = [add('Bakery', since)];
			changes.changedSince(TWO_DAYS_AGO, later({ effect: '19.41', transactions }));
			await openTwoDays();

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
		await openTwoDays();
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
		await openTwoDays();
		for (const amount of ['−$58.43', '+$7.25']) expectAmount(said(), amount);
		expect(said()).not.toMatch(/51\.18|19\.41/);
	});

	it('says nothing when the books say the same as then', async () => {
		addTwoDays();
		await openTwoDays();
		expect(asked('/api/changes/later')).toEqual({ day: TWO_DAYS_AGO });
		expect(said()).not.toMatch(/the books said|from before/i);
	});

	it('does not hold up the page', async () => {
		addTwoDays();
		changes.changedSince(TWO_DAYS_AGO, later({ transactions: [add('Corner Market')] }));
		const release = backend.hold('GET', /changes\/later/);
		await openTwoDays();

		expectAmount(said(), '+$346.07');
		expect(table('Money')).toBeVisible();
		expect(chart(/Net worth.*Dec 22.*Dec 24/)).toBeVisible();
		release();
		await waitFor(() => expect(said()).toContain('the books said'));
	});

	it('is no failure of the page when it fails, and says why', async () => {
		addTwoDays();
		backend.failAll('GET', /changes\/later/, 'The disk is full');
		await openTwoDays();

		await waitFor(() => expect(said()).toContain('The disk is full'));
		expectAmount(said(), '+$346.07');
		expect(table('Money')).toBeVisible();
		expect(chart(/Net worth.*Dec 22.*Dec 24/)).toBeVisible();
	});

	it('is about the day that is shown, also when the answer for another one is late', async () => {
		addTwoDays();
		changes.changedSince(TWO_DAYS_AGO, later({ transactions: [add('Corner Market')] }));
		const release = backend.hold('GET', /changes\/later\?day=2026-12-22/);
		await openTwoDays();
		await choosePeriod('1 week');
		expect(asked('/api/changes/later')).toEqual({ day: '2026-12-17' });
		release();
		await settle();
		expect(said()).not.toMatch(/the books said|58\.43/);
	});

	it('goes away when another day is chosen', async () => {
		addTwoDays();
		changes.changedSince(TWO_DAYS_AGO, later({ transactions: [add('Corner Market')] }));
		await openTwoDays();
		expect(said()).toContain('the books said');
		await choosePeriod('1 week');
		expect(said()).not.toContain('the books said');
	});

	it('is only about the net worth', async () => {
		addTwoDays();
		changes.changedSince(TWO_DAYS_AGO, later({ transactions: [add('Corner Market')] }));
		await openTwoDays();
		backend.reads.length = 0;
		await choose(viewField(), 'Checking');
		await settle();
		expect(asked('/api/changes/later')).toBeUndefined();
		expect(said()).not.toContain('the books said');
	});
});
