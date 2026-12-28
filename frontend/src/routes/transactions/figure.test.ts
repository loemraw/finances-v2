import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	address,
	backend,
	budget,
	changes,
	choose,
	expectAmount,
	findAlert,
	flow,
	follow,
	goBack,
	open,
	pick,
	rowOf,
	settle,
	showOlderFromKeyboard,
	textOf,
	textOutsideTables,
	transactions
} from '../accounts/testing/harness';
import { DECEMBER, linksTo, openBudget, showOutside } from '../budgets/testing/helpers';
import {
	addGroceries,
	addTwoDays,
	CHECKING,
	openTwoDays,
	table as tableOfChanges,
	TODAY,
	TWO_DAYS_AGO
} from '../changes/testing/helpers';
import { diagram, MONTH, openFlow, queryOf, table as tableOfFlow } from '../flow/testing/helpers';
import { detailsOf, listed, picker, search, searched, wordsAt } from './testing/helpers';

/** Which part of a transaction counted, as its row says it. One that counted in full doesn't. */
const PART = /counts as (\S+) here/;
const partOf = (who: string) => PART.exec(wordsAt(who))?.[1];

/** What the list says it was opened for, up to the name. */
const HEADING = /(\S+) in (\d+) (transactions?), for /;
const heading = () => HEADING.exec(textOutsideTables())?.[0];

/** The same with the name, which may be followed by something else but not go on. */
function expectHeading(amount: string, count: number, name: string): void {
	const what = `${amount} in ${count} ${count === 1 ? 'transaction' : 'transactions'}, for ${name}`;
	const [before, after] = textOutsideTables().replace('+$', '$').split(what);
	expect(after, `"${what}" in "${before}"`).toBeDefined();
	expect(after, 'the name goes on').not.toMatch(/^(:|\w)/);
}

const MORTGAGE = 'Expenses:Home:Mortgage';

/** A payment that counts in full, though what it paid back made the loan smaller. */
function addMortgage(): { query: string; id: string } {
	addTwoDays();
	const id = transactions.add(
		[
			'2026-12-02 * Wells Fargo',
			'    Expenses:Home:Mortgage  1704.75 USD',
			'    Liabilities:Wells Fargo:Mortgage  715.25 USD',
			`    ${CHECKING}`
		].join('\n')
	);
	budget.spend(DECEMBER, { [MORTGAGE]: '-2420' });
	const query = budget.queryOf(MORTGAGE, DECEMBER);
	transactions.behind(query, { [id]: '-2420' }, '-2420');
	return { query, id };
}

async function openMortgage(): Promise<void> {
	await openBudget();
	await showOutside();
	await pick('Home: Mortgage');
	await screen.findByRole('table', { name: 'Transactions' });
}

/** What was last asked for in the list, and whether that was with the parts that count. */
function askedList(): { q: string; isCounted: boolean } {
	const last = backend.reads.filter((read) => read.startsWith('/api/transactions?')).at(-1)!;
	const isCounted = /[?&]counted=true(&|$)/.test(last);
	return { q: /[?&]q=(.*)$/.exec(last)?.[1] ?? '', isCounted };
}

/** That the list is one that anyone could have searched for. */
function expectOrdinary(): void {
	expect(heading()).toBeUndefined();
	expect(document.body).not.toHaveTextContent(/counts as|Show without this/);
	expect(askedList().isCounted).toBe(false);
	expect(document.body).not.toHaveTextContent(/null|undefined/);
}

describe('a list that was opened from a figure', () => {
	it('says what the figure is, and which part of each transaction counted', async () => {
		const { query } = addMortgage();
		await openMortgage();

		expectHeading('−$2,420.00', 1, 'Home: Mortgage');
		expect(listed()).toEqual(['Wells Fargo, Dec 2']);
		expect(partOf('Wells Fargo, Dec 2')).toBe('−$2,420.00');
		expectAmount(wordsAt('Wells Fargo, Dec 2'), '−$1,704.75');
		expect(searched()).toBe(query);
		expect(askedList().isCounted).toBe(true);
	});

	it('leads from a reason in "What changed" to exactly the transactions behind it', async () => {
		addTwoDays();
		addGroceries();
		await openTwoDays();
		const query = changes.queryOf('Expenses:Food:Groceries', TWO_DAYS_AGO, TODAY);
		const [link] = linksTo(query, rowOf(tableOfChanges('Money'), 'Food: Groceries'));
		await open(link!.getAttribute('href')!);
		await screen.findByRole('table', { name: 'Transactions' });

		expectHeading('−$96.40', 2, 'Food: Groceries');
		expect(listed()).toEqual(["Trader Joe's, Dec 24", 'Whole Foods, Dec 23']);
		const split = 'Whole Foods, Dec 23';
		expect(partOf(split)).toBe('−$61.40');
		expectAmount(wordsAt(split), '−$18.60');
		expect(wordsAt(split)).not.toContain('80.00');
		expect(partOf("Trader Joe's, Dec 24"), 'all of it counted').toBeUndefined();
		await fireEvent.click(detailsOf(split));
		await waitFor(() => expectAmount(wordsAt(split), '−$80.00'));
		expect(partOf(split)).toBe('−$61.40');
	});

	it.each([
		['Food', 'Expenses:Food', 'Food, −$612.40', '-612.4', '−$612.40'],
		['Food: Groceries', 'Expenses:Food:Groceries', 'Groceries, −$602.15', '-602.15', '−$602.15'],
		['Salary', 'Income:Salary', 'Salary, $5,200.00', '5200', '$5,200.00']
	])('leads from %s in "Cash flow" to its transactions', async (name, id, link, part, says) => {
		addTwoDays();
		flow.between('2026-12-01', '2026-12-31', MONTH);
		const it = transactions.add(`2026-12-03 * Someone\n    ${CHECKING}  ${part} USD\n    ${id}`);
		transactions.behind(queryOf(id), { [it]: part }, part);
		await openFlow();
		const [node] = screen.getAllByRole('link', { name: link });
		await open(node!.getAttribute('href')!);
		await screen.findByRole('table', { name: 'Transactions' });

		expectHeading(says, 1, name);
		expect(listed()).toEqual(['Someone, Dec 3']);
		expect(partOf('Someone, Dec 3'), 'all of it counted').toBeUndefined();
	});

	it('leads from what nothing explains on Budgets to its transactions', async () => {
		addTwoDays();
		const account = 'Equity:Unexplained changes';
		budget.spend(DECEMBER, { [account]: '-45.10' });
		const id = transactions.add(`2026-12-05 * Update\n    ${account}  45.10 USD\n    ${CHECKING}`);
		const query = budget.queryOf(account, DECEMBER);
		transactions.behind(query, { [id]: '-45.10' }, '-45.10');
		await openBudget();
		await open(linksTo(query)[0]!.getAttribute('href')!);
		await screen.findByRole('table', { name: 'Transactions' });

		expectHeading('−$45.10', 1, 'Unexplained changes');
	});

	it('takes the figure from the server, and does not add up what is on the page', async () => {
		const { query, id } = addMortgage();
		transactions.behind(query, { [id]: '-1.25' }, '-7.77');
		await openMortgage();
		expectHeading('−$7.77', 1, 'Home: Mortgage');
		expect(partOf('Wells Fargo, Dec 2')).toBe('−$1.25');
	});

	it('counts all transactions, also those that are not shown yet, and older ones too', async () => {
		addTwoDays();
		const parts: Record<string, string> = {};
		for (let index = 0; index < 130; index++) {
			const entry = `2026-12-02 * Shop ${index}\n    ${MORTGAGE}  2.00 USD\n    ${CHECKING}`;
			parts[transactions.add(entry)] = '-1.5';
		}
		budget.spend(DECEMBER, { [MORTGAGE]: '-195' });
		transactions.behind(budget.queryOf(MORTGAGE, DECEMBER), parts, '-195');
		await openMortgage();
		expect(listed()).toHaveLength(100);
		expectHeading('−$195.00', 130, 'Home: Mortgage');

		await showOlderFromKeyboard();
		await waitFor(() => expect(listed()).toHaveLength(130));
		expect(askedList().isCounted).toBe(true);
		expect(partOf('Shop 0, Dec 2')).toBe('−$1.50');
		expectHeading('−$195.00', 130, 'Home: Mortgage');
	});

	it('says how much counts also when that is more than what is shown', async () => {
		// The row says −$1,704.75, because the rest made the loan smaller.
		addMortgage();
		await openMortgage();
		expect(partOf('Wells Fargo, Dec 2')).toBe('−$2,420.00');
	});

	it('goes on counting after a save, with what the figure is by then', async () => {
		addTwoDays();
		const { wholeFoods } = addGroceries();
		const query = changes.queryOf('Expenses:Food:Groceries', TWO_DAYS_AGO, TODAY);
		transactions.declare('Expenses:Gifts');
		await openTwoDays();
		await open(linksTo(query)[0]!.getAttribute('href')!);
		await waitFor(() => expect(picker("Trader Joe's, Dec 24")).toBeEnabled());
		transactions.behind(query, { [wholeFoods]: '-61.4' }, '-61.4');
		await choose(picker("Trader Joe's, Dec 24"), 'Gifts');

		await waitFor(() => expect(listed()).toEqual(['Whole Foods, Dec 23']));
		expectHeading('−$61.40', 1, 'Food: Groceries');
		expect(partOf('Whole Foods, Dec 23')).toBe('−$61.40');
	});

	it('becomes an ordinary search with "Show without this", and Back brings it back', async () => {
		const { query } = addMortgage();
		await openMortgage();
		const counted = address();
		await pick('Show without this');

		await waitFor(expectOrdinary);
		expect(searched()).toBe(query);
		expect(listed()).toEqual(['Wells Fargo, Dec 2']);
		expectAmount(wordsAt('Wells Fargo, Dec 2'), '−$1,704.75');
		expect(document.activeElement).not.toBe(document.body);

		await open(counted);
		await waitFor(() => expectHeading('−$2,420.00', 1, 'Home: Mortgage'));
		expect(partOf('Wells Fargo, Dec 2')).toBe('−$2,420.00');
	});

	it('is over once someone searches for something else', async () => {
		addMortgage();
		await openMortgage();
		await search('desc:Wells');
		await settle();
		expectOrdinary();
		expect(listed()).toEqual(['Wells Fargo, Dec 2']);
	});

	it('is not what someone sees who types the same search', async () => {
		const { query } = addMortgage();
		await open('/transactions');
		await search(query);
		await settle();
		expectOrdinary();
		expect(listed()).toEqual(['Wells Fargo, Dec 2']);
	});

	it('says why it could not be loaded, and claims no figure', async () => {
		addMortgage();
		await openBudget();
		backend.failAll('GET', /\/api\/transactions/, 'The disk is full');
		await showOutside();
		await pick('Home: Mortgage');
		await findAlert('The disk is full');
		expect(textOf(document.body)).not.toMatch(/in \d+ transactions?,|\$0\.00/);
	});

	it('says so when nothing is left behind the figure', async () => {
		const { query } = addMortgage();
		await openBudget();
		transactions.behind(query, {}, '0');
		await showOutside();
		await pick('Home: Mortgage');
		await settle();
		expect(document.body).toHaveTextContent('Nothing found');
		expect(document.body).not.toHaveTextContent(/null|undefined/);
		expect(screen.queryByRole('alert')).toBeNull();
	});
});

describe('Back from a list that was opened from a figure', () => {
	/** A month of Cash flow and two days of What changed, with a transaction behind each figure. */
	function addAll(): void {
		addTwoDays();
		addGroceries();
		flow.between('2026-12-01', '2026-12-31', MONTH);
		const it = transactions.add(
			`2026-12-03 * Someone\n    ${CHECKING}  -20 USD\n    Expenses:Food:Groceries`
		);
		for (const id of ['Expenses:Food:Groceries', 'Expenses:Home:Mortgage:Interest']) {
			transactions.behind(queryOf(id), { [it]: '-20' }, '-20');
		}
	}
	const inTable = (table: () => HTMLElement, name: string) => () =>
		within(table()).getByRole('link', { name });
	const changesTable = () => tableOfChanges('Money');

	it.each([
		['a reason in "What changed"', openTwoDays, inTable(changesTable, 'Food: Groceries')],
		['a row of "Cash flow"', openFlow, inTable(tableOfFlow, 'Groceries')],
		['a part of a row of "Cash flow"', openFlow, inTable(tableOfFlow, 'Interest')],
		['the diagram', openFlow, inTable(() => diagram(), 'Groceries, −$602.15')]
	])('leads to the link one came from: %s', async (_, openPage, find) => {
		addAll();
		await openPage(true);
		await follow(find());
		await screen.findByRole('table', { name: 'Transactions' });
		await goBack();

		await waitFor(() => expect(find()).toHaveFocus());
		// A page that is opened anew starts at the top.
		const page = address();
		await open('/transactions', true);
		await open(page, true);
		await settle();
		expect(find()).not.toHaveFocus();
	});

	it('leads there also when one went on to another list', async () => {
		addAll();
		await openTwoDays(true);
		const find = inTable(changesTable, 'Food: Groceries');
		await follow(find());
		await follow(await screen.findByRole('link', { name: 'Show without this' }));
		await goBack();
		await screen.findByRole('link', { name: 'Show without this' });
		await goBack();
		await waitFor(() => expect(find()).toHaveFocus());
	});

	it('does not lose the focus when that link is in a list that is closed again', async () => {
		addAll();
		const it = transactions.get(
			transactions.add(`2026-12-20 * Late One\n    Expenses:Food  5 USD\n    ${CHECKING}`)
		);
		changes.changedSince(TWO_DAYS_AGO, {
			...{ said: '325640.12', says: '325635.12', effect: '-5', others: '0' },
			transactions: [{ ...it, since: 'added' }]
		});
		await openTwoDays(true);
		const find = () =>
			within(screen.getByRole('region', { name: 'Changed afterwards' })).getByRole('link', {
				name: /Late One/
			});
		const section = screen.getByRole('region', { name: 'Changed afterwards' });
		await fireEvent.click(section.querySelector('summary, button[aria-expanded]')!);
		await follow(find());
		await screen.findByRole('table', { name: 'Transactions' });
		await goBack();
		await waitFor(() => expect(document.activeElement).not.toBe(document.body));
		expect(textOf(document.activeElement!)).toMatch(/Late One|\+\$346\.07/);
	});
});

describe('every figure on Budgets', () => {
	it('reveals the outside row again after Back from its transactions', async () => {
		addMortgage();
		await openMortgage();
		await goBack();
		const table = await screen.findByRole('table', { name: 'Outside budget' });
		expect(within(table).getByRole('link', { name: 'Home: Mortgage' })).toBeVisible();
	});

	it('leads to a list with the parts that count', async () => {
		const { query } = addMortgage();
		budget.spend(DECEMBER, { 'Expenses:Rent': '-5200' });
		budget.addTarget('Expenses:Rent', '-5000', DECEMBER);
		transactions.behind(budget.queryOf('Expenses:Rent', DECEMBER), {}, '-5200');
		await openBudget();
		await showOutside();
		const links = [...linksTo(query), ...linksTo(budget.queryOf('Expenses:Rent', DECEMBER))].map(
			(link) => link.getAttribute('href')!
		);
		expect(links.length).toBeGreaterThanOrEqual(2);
		for (const link of links) {
			await open(link);
			await settle();
			expect(askedList().isCounted, link).toBe(true);
		}
		expect(within(document.body).queryByRole('alert')).toBeNull();
	});
});
