import { fireEvent, screen, waitFor, within } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import {
	backend,
	budget,
	choose,
	expectFieldError,
	expectAmount,
	field,
	findAlert,
	open,
	optionsOf,
	prepare,
	press,
	settle,
	statusText,
	textOf
} from '../accounts/testing/harness';
import { click, dropDisabledFocus } from '../transactions/testing/helpers';
import {
	addMonth,
	BROKERAGE,
	chooseMonths,
	DECEMBER,
	fillIn,
	formCalled,
	formIsClosed,
	isChosen,
	line,
	listed,
	openBudget,
	openForm,
	showOutside,
	figure,
	words
} from './testing/helpers';

const GROCERIES = 'Expenses:Groceries';
const EDIT = 'Edit budget for Groceries';
const INCLUDE = 'Include in budget for Groceries';
const ADD = 'Add to budget';
const SAVE_PATH = '/api/budget/target?spending=true';

/** The target of something in each month from November to February. */
const targets = (id: string) =>
	['2026-11', '2026-12', '2027-01', '2027-02'].map(
		(month) => budget.target(id, month)?.amount ?? null
	);

describe('budgeting for spending', () => {
	it.each([
		{ months: 'From December on', after: ['-500', '-600', '-600', '-600'] },
		{ months: 'Only December', after: ['-500', '-600', '-500', '-500'] }
	])('is for the months it says: "$months"', async ({ months, after }) => {
		addMonth();
		budget.addTarget(GROCERIES, '-500', '2026-10');
		await openBudget();
		expect(words('Groceries')).toMatch(/20\.00/);

		const form = await openForm(EDIT);
		await fillIn(form, '600', months);
		await press('Save', form);
		await formIsClosed();

		expect(targets(GROCERIES)).toEqual(after);
		expect(backend.saved, 'one step to undo').toHaveLength(1);
		expect(backend.sent[0]?.path).toBe(SAVE_PATH);
		await waitFor(() => expect(words('Groceries')).toMatch(/120\.00/));
		const isMarked = words('Groceries').includes('Only this month');
		expect(isMarked).toBe(months === 'Only December');
	});

	it('is for the month that is open, whichever that is', async () => {
		addMonth();
		await openBudget('/budgets?month=2027-01', 'January 2027');
		const form = await openForm(ADD);
		expect(form).toHaveTextContent('From January on');
		await choose(field('What for', form), 'Groceries');
		await fillIn(form, '600', 'Only January');
		await press('Save', form);
		await formIsClosed();

		expect(targets(GROCERIES)).toEqual([null, null, '-600', null]);
	});

	it.each([
		['Groceries', GROCERIES, '1,600.50', '-1600.5'],
		['Groceries', GROCERIES, '0', '0'],
		['Brokerage', BROKERAGE, '400', '-400']
	])('gives an amount for %s (%s) its sign: %s', async (name, id, typed, saved) => {
		addMonth();
		await openBudget();
		const form = await openForm(`Include in budget for ${name}`);
		await fillIn(form, typed, 'From December on');
		await press('Save', form);
		await formIsClosed();

		expect(budget.target(id, DECEMBER)?.amount).toBe(saved);
		await waitFor(() => expect(listed('In budget', [name])).toEqual([name]));
	});

	it.each([
		['Groceries', GROCERIES, '-600'],
		['Groceries', GROCERIES, '0'],
		['Brokerage', BROKERAGE, '-400'],
		['Groceries', GROCERIES, '-6200.5']
	])('keeps the amount of %s (%s) at %s when only saved again', async (name, id, amount) => {
		addMonth();
		budget.addTarget(id, amount, '2026-10');
		await openBudget();
		const form = await openForm(`Edit budget for ${name}`);
		await chooseMonths(form, 'From December on');
		await press('Save', form);
		await settle(); // a form that starts empty can say so instead

		expect(targets(id)).toEqual([amount, amount, amount, amount]);
	});

	it('starts with the saved scope and defaults new items to this month only', async () => {
		addMonth();
		budget.addTarget(GROCERIES, '-600', '2026-10');
		budget.addTarget('Expenses:Rent', '-1500', DECEMBER, { only_month: true });
		await openBudget();
		for (const [button, months] of [
			['Edit budget for Rent', 'Only December'],
			[EDIT, 'From December on'],
			['Include in budget for Brokerage', 'Only December'],
			[ADD, 'Only December']
		] as const) {
			const form = await openForm(button);
			expect(isChosen(form, months), `${button}: ${months}`).toBe(true);
			await press('Cancel', form);
			await formIsClosed();
		}
	});

	it('only offers the spending choice of two names, excluding salary and incoming plans', async () => {
		addMonth();
		budget.declare('Expenses:Gifts', 'Income:Gifts');
		budget.addTarget(BROKERAGE, '25', DECEMBER);
		await openBudget();
		const form = await openForm(ADD);
		const picker = field('What for', form);
		expect(optionsOf(picker)).not.toContain('Salary');
		expect(optionsOf(picker)).not.toContain('Brokerage');
		await choose(picker, 'Gifts');
		await fillIn(form, '25', 'From December on');
		await press('Save', form);
		await formIsClosed();
		expect(budget.target('Expenses:Gifts', DECEMBER)?.amount).toBe('-25');
		expect(budget.target('Income:Gifts', DECEMBER)).toBeUndefined();
	});

	it('toggles the editor by row or arrow, discarding the draft on Cancel', async () => {
		addMonth();
		budget.addTarget(GROCERIES, '-500', DECEMBER);
		await openBudget();
		const toggle = screen.getByRole('button', { name: EDIT });
		expect(toggle).toHaveAttribute('aria-expanded', 'false');
		await fireEvent.click(line('Groceries'));
		const form = await screen.findByRole('form', { name: EDIT });
		expect(toggle).toHaveAttribute('aria-expanded', 'true');
		expect(field('Budgeted', form).value).toMatch(/^500(\.00)?$/);
		await fillIn(form, '654', 'Only December');
		await press('Cancel', form);
		await formIsClosed();
		const again = await openForm(EDIT);
		expect(field('Budgeted', again).value).toMatch(/^500(\.00)?$/);
		await press(EDIT);
		await formIsClosed();
		expect(backend.sent).toEqual([]);
	});

	it('includes at zero, updates the chart and totals, and leaves the other outside rows visible', async () => {
		addMonth();
		await openBudget();
		await showOutside();
		await fireEvent.click(line('Groceries'));
		const form = await screen.findByRole('form', { name: INCLUDE });
		await fillIn(form, '0', 'Only December');
		await press('Save', form);
		await formIsClosed();
		await waitFor(() => expect(listed('In budget', ['Groceries'])).toEqual(['Groceries']));
		expect(targets(GROCERIES)).toEqual([null, '0', null, null]);
		expectAmount(figure('Remaining'), '−$480.00');
		expect(screen.getByRole('slider', { name: 'Spending by day' })).toHaveAttribute(
			'aria-valuetext',
			expect.stringContaining('$480.00')
		);
		const toggle = screen.getByRole('button', { name: /^Outside budget \(3\)/ });
		expect(toggle).toHaveAttribute('aria-expanded', 'true');
		expectAmount(textOf(toggle), '$1,880.00');
		expect(listed('Outside budget', ['Clothes'])).toEqual(['Clothes']);
		await waitFor(() => expect(statusText()).toMatch(/Groceries.*budget.*\$0\.00.*December/i));
		expect(document.activeElement).not.toBe(document.body);
		expect(document.activeElement).toBeVisible();
	});

	it('can be for something that had no money this month', async () => {
		addMonth();
		budget.declare('Expenses:Travel', 'Expenses:Food:Restaurants');
		await openBudget();
		let form = await openForm(ADD);
		await fillIn(form, '250', 'From December on');
		await press('Save', form);
		await settle();
		expect(field('What for', form), 'nothing is picked yet').toHaveAttribute(
			'aria-invalid',
			'true'
		);
		await press('Cancel', form);
		await formIsClosed();
		expect(backend.sent).toEqual([]);

		form = await openForm(ADD);
		const picker = field('What for', form);
		expect(within(picker).getByRole('option', { name: 'Food: Restaurants' })).toBeEnabled();
		await choose(picker, 'Travel');
		await fillIn(form, '250', 'From December on');
		await press('Save', form);

		await waitFor(() => expect(listed('In budget', ['Travel'])).toEqual(['Travel']));
		expect(words('Travel')).toMatch(/250\.00/);
		expect(targets('Expenses:Travel')).toEqual([null, '-250', '-250', '-250']);
	});

	it.each(['', 'a lot', '1,5', '-600', '−1'])(
		'needs an amount, which "%s" is not',
		async (typed) => {
			addMonth();
			await openBudget();
			const form = await openForm(INCLUDE);
			await fillIn(form, typed, 'Only December');
			await press('Save', form);

			await expectFieldError('Budgeted', typed === '' ? 'Enter an amount' : '', () =>
				formCalled(INCLUDE)
			);
			await settle();
			expect(field('Budgeted', form)).toHaveValue(typed);
			expect(backend.sent).toEqual([]);
		}
	);
});

describe('removing a target', () => {
	it.each([
		{ months: 'From December on', after: ['-600', null, null, null] },
		{ months: 'Only December', after: ['-600', null, '-600', '-600'] }
	])('follows the same choice: "$months"', async ({ months, after }) => {
		addMonth();
		budget.addTarget(GROCERIES, '-600', '2026-10');
		await openBudget();
		const form = await openForm(EDIT);
		await chooseMonths(form, months);
		await press('Remove from budget', form);
		await formIsClosed();

		expect(targets(GROCERIES)).toEqual(after);
		expect(backend.sent[0]?.path).toBe(SAVE_PATH);
		await showOutside();
		expect(listed('Outside budget', ['Groceries'])).toEqual(['Groceries']);
		expect(listed('In budget', ['Groceries'])).toEqual([]);
	});

	it('is not offered when there is none', async () => {
		addMonth();
		await openBudget();
		const form = await openForm(INCLUDE);
		expect(within(form).queryByRole('button', { name: 'Remove from budget' })).toBeNull();
	});
});

describe('what a target can be added for', () => {
	it('leaves out what is inside or around something that has one', async () => {
		addMonth();
		budget.spend(DECEMBER, {
			'Expenses:Home:Mortgage:Interest': '-900',
			'Expenses:Home:Mortgage insurance': '-40',
			'Expenses:Home:Repairs': '-60'
		});
		budget.addTarget('Expenses:Home:Mortgage', '-1000', '2026-10');
		await openBudget();
		const offered = async (month: string) => {
			const form = await openForm(ADD);
			expect(form).toHaveTextContent(`From ${month} on`);
			return optionsOf(field('What for', form));
		};

		const now = await offered('December');
		expect(now).not.toContain('Home: Mortgage: Interest');
		expect(now).not.toContain('Home: Mortgage');
		expect(now).not.toContain('Home');
		expect(now).toEqual(expect.arrayContaining(['Home: Mortgage insurance', 'Home: Repairs']));

		// It had none yet in September.
		await openBudget('/budgets?month=2026-09', 'September 2026');
		expect(await offered('September')).toEqual(
			expect.arrayContaining(['Home', 'Home: Mortgage', 'Home: Mortgage: Interest'])
		);
	});
});

describe('an account with a target that becomes an everyday one', () => {
	it.each([
		{ what: 'every month', only_month: false, after: ['-400', null, null, null] },
		{ what: 'December', only_month: true, after: [null, null, null, null] }
	])('keeps the target of $what, which can only be removed', async ({ only_month, after }) => {
		addMonth();
		budget.addTarget(BROKERAGE, '-400', only_month ? DECEMBER : '2026-10', { only_month });
		backend.accountCalled('Brokerage')!.everyday = true;
		await openBudget();

		expect(listed('In budget', ['Brokerage'])).toEqual([]);
		expect(document.body).toHaveTextContent(/counts?|everyday/i);
		expect(screen.queryByRole('button', { name: /^(Include|Edit).*Brokerage/ })).toBeNull();
		await click(screen.getByRole('button', { name: /^Remove.*budget/i }));
		await waitFor(() =>
			expect(screen.queryByRole('button', { name: /^Remove.*budget/i })).toBeNull()
		);
		await settle();
		expect(targets(BROKERAGE)).toEqual(after);
		expect(backend.sent).toHaveLength(1);
		expect(screen.queryByRole('alert')).toBeNull();
		expect(document.activeElement, 'its button is gone').not.toBe(document.body);
	});

	it('keeps one written by hand, which can only be changed there', async () => {
		addMonth();
		budget.addTarget(BROKERAGE, '-400', '2026-10', { by_hand: true });
		backend.accountCalled('Brokerage')!.everyday = true;
		await openBudget();

		expect(listed('In budget', ['Brokerage'])).toEqual([]);
		expect(document.body).toHaveTextContent(/Brokerage/);
		expect(document.body).toHaveTextContent(/budget\.journal/);
		expect(screen.queryByRole('button', { name: /Brokerage|Remove/ })).toBeNull();
		expect(document.body).toHaveTextContent(/counts?|everyday/i);
	});
});

describe('a target that is not saved', () => {
	it.each(['The disk is full', "Couldn't reach the app"])(
		'keeps the focus on the page when removing fails: %s',
		async (reason) => {
			addMonth();
			budget.addTarget(GROCERIES, '-500', '2026-10');
			await openBudget();
			const form = await openForm(EDIT);
			const release = backend.hold('PUT', /./);
			await click(within(form).getByRole('button', { name: 'Remove from budget' }));
			await waitFor(() => expect(backend.sent).toHaveLength(1));
			dropDisabledFocus();
			if (reason === 'The disk is full') backend.failNext('PUT', /./, reason);
			else backend.offline = true;
			release();

			await findAlert(reason);
			await settle();
			expect(document.activeElement).not.toBe(document.body);
		}
	);

	const TRAVEL = 'Expenses:Travel';
	const LOST = [
		{ what: 'a change', id: GROCERIES, had: '-500', opener: 'Edit budget for Groceries' },
		{ what: 'a new one', id: GROCERIES, had: null, opener: 'Include in budget for Groceries' },
		{ what: 'an added one', id: TRAVEL, had: null, opener: 'Add to budget' },
		// Without its target, a line in which nothing happened is gone, and what is open in it.
		{ what: 'a removal', id: TRAVEL, had: '-250', opener: 'Edit budget for Travel' }
	];
	it.each(LOST.flatMap((one) => [false, true].map((isOffline) => ({ ...one, isOffline }))))(
		'shows what is so when only the answer is lost: $what, with "Try again": $isOffline',
		async ({ what, id, had, opener, isOffline }) => {
			addMonth();
			budget.declare(TRAVEL);
			if (had) budget.addTarget(id, had, '2026-10');
			await openBudget();
			const isAdded = opener === 'Add to budget';
			const name = id === TRAVEL ? 'Travel' : 'Groceries';
			const form = await openForm(opener);
			if (isAdded) await choose(field('What for', form), name);
			backend.losesAnswer = true;
			backend.offlineAfterSave = isOffline;
			if (what === 'a removal') await press('Remove from budget', form);
			else {
				await fillIn(form, '600', 'From December on');
				await press('Save', form);
			}

			if (isOffline) {
				const again = await screen.findByRole('button', { name: 'Try again' });
				backend.offline = backend.offlineAfterSave = false;
				await click(again);
			}

			const isThere = what !== 'a removal';
			await waitFor(() => expect(listed('In budget', [name])).toEqual(isThere ? [name] : []));
			await settle();
			if (isThere) expect(words(name)).toMatch(/600\.00/);
			expect(budget.target(id, DECEMBER)?.amount).toBe(isThere ? '-600' : undefined);
			const said = [...screen.queryAllByRole('alert').map(textOf), statusText()].join(' ');
			expect(said).toMatch(/(isn't|not) clear|may not have been/i);
			expect(backend.sent, 'nothing is sent again by itself').toHaveLength(1);
		}
	);

	it.each([
		{ why: 'another one is in the way', button: 'Save', reason: 'Restaurants' },
		{ why: 'saving fails', button: 'Save', reason: 'The disk is full' },
		{ why: 'the app is unreachable', button: 'Save', reason: "Couldn't reach the app" },
		{ why: 'removing fails', button: 'Remove from budget', reason: 'The disk is full' }
	])('stays in the form with the reason when $why', async ({ button, reason }) => {
		addMonth();
		const isTaken = reason === 'Restaurants';
		if (!isTaken) budget.addTarget(GROCERIES, '-500', '2026-10');
		await openBudget();
		const name = isTaken ? INCLUDE : EDIT;
		const form = await openForm(name);
		// The other budget appears after this form has opened.
		if (isTaken) budget.addTarget('Expenses:Groceries:Restaurants', '-100', DECEMBER);
		await fillIn(form, '600', 'Only December');
		if (reason === 'The disk is full') backend.failNext('PUT', /./, reason);
		backend.offline = reason.startsWith("Couldn't");
		await press(button, form);

		await findAlert(reason);
		await settle();
		expect(field('Budgeted', formCalled(name))).toHaveValue('600');
		expect(isChosen(formCalled(name), 'Only December')).toBe(true);
		expect(targets(GROCERIES)).toEqual(Array(4).fill(isTaken ? null : '-500'));
		// Without an answer, nobody knows. Otherwise it wasn't saved, and nothing says that it was.
		const unclear = backend.offline ? "It isn't clear whether that was saved." : '';
		expect(statusText()).toContain(unclear);
		expect(statusText().replace(unclear, '')).not.toMatch(/saved|removed/i);
		if (isTaken) return;

		backend.offline = false;
		await press(button, formCalled(name));
		await formIsClosed();
		const saved = button === 'Save' ? '-600' : null;
		expect(targets(GROCERIES)).toEqual(['-500', saved, '-500', '-500']);
		expect(screen.queryByRole('alert')).toBeNull();
	});

	it('does not look like that when it was saved and only the page cannot refresh', async () => {
		addMonth();
		await openBudget();
		const form = await openForm(INCLUDE);
		await fillIn(form, '600', 'From December on');
		backend.offlineAfterSave = true;
		await press('Save', form);

		await waitFor(() => expect(statusText()).toMatch(/couldn't refresh/i));
		expect(screen.queryByRole('alert')).toBeNull();
		expect(budget.target(GROCERIES, DECEMBER)?.amount).toBe('-600');
		expect(statusText()).toMatch(/budget|saved/i);
		expect(backend.sent).toHaveLength(1);

		backend.offline = false;
		await press('Try again');
		await waitFor(() => expect(listed('In budget', ['Groceries'])).toEqual(['Groceries']));
		expect(backend.sent).toHaveLength(1);
	});
});

describe('going to another month', () => {
	it('does not take along a form that says the wrong month', async () => {
		addMonth();
		await openBudget();
		const form = await openForm(INCLUDE);
		await fillIn(form, '600', 'Only December');
		await openBudget('/budgets?month=2026-11', 'November 2026');
		await settle();

		expect(document.body).not.toHaveTextContent(/From December on|Only December/);
	});

	it('stays there when a save is answered later', async () => {
		addMonth();
		await openBudget();
		const form = await openForm(INCLUDE);
		await fillIn(form, '600', 'Only December');
		const release = backend.hold('PUT', /./);
		await press('Save', form);
		await waitFor(() => expect(backend.sent).toHaveLength(1));

		await open('/budgets?month=2026-11');
		release();
		await waitFor(() => expect(backend.saved).toHaveLength(1));
		await settle();

		expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('November 2026');
		expect(listed('In budget', ['Groceries'])).toEqual([]);
		expect(targets(GROCERIES)).toEqual([null, '-600', null, null]);
	});

	/**
	 * Saves a target in November, and types another one in December before that is answered.
	 * Afterwards, what is booked on the category isn't a line without a target any more.
	 */
	async function startBoth(): Promise<{ finishNovember: () => void }> {
		addMonth();
		budget.spend('2026-11', { [GROCERIES]: '-450' });
		await openBudget('/budgets?month=2026-11', 'November 2026');
		const november = await openForm(INCLUDE);
		await fillIn(november, '500', 'From November on');
		const finishNovember = backend.hold('PUT', /./);
		await press('Save', november);
		await waitFor(() => expect(backend.sent).toHaveLength(1));
		backend.holdNoMore();

		await openBudget();
		const december = await openForm(INCLUDE);
		await fillIn(december, '700', 'Only December');
		return { finishNovember };
	}

	/** That December's form is still as it was typed, once November is saved and shown. */
	function groceriesForm(): HTMLElement {
		return screen.queryByRole('form', { name: INCLUDE }) ?? formCalled(EDIT);
	}

	async function expectUntouched(): Promise<void> {
		await waitFor(() => expect(budget.target(GROCERIES, '2026-11')?.amount).toBe('-500'));
		await settle();
		expect(field('Budgeted', groceriesForm())).toHaveValue('700');
		expect(isChosen(groceriesForm(), 'Only December')).toBe(true);
	}

	it('leaves the form there alone when the save is answered later', async () => {
		const { finishNovember } = await startBoth();
		finishNovember();
		await expectUntouched();
		expect(targets(GROCERIES)).toEqual(['-500', '-500', '-500', '-500']);

		await press('Save', groceriesForm());
		await formIsClosed();
		expect(targets(GROCERIES)).toEqual(['-500', '-700', '-500', '-500']);
		await waitFor(() => expect(words('Groceries')).toMatch(/220\.00/));
		expect(listed('In budget', ['Groceries'])).toEqual(['Groceries']);
	});

	it('leaves the form there alone also while that is being saved', async () => {
		const { finishNovember } = await startBoth();
		const finishDecember = backend.hold('PUT', /./);
		await press('Save', groceriesForm());
		await waitFor(() => expect(backend.sent).toHaveLength(2));
		finishNovember();
		await expectUntouched();
		expect(backend.saved, 'only that of November').toHaveLength(1);
		finishDecember();

		await formIsClosed();
		await settle();
		expect(targets(GROCERIES)).toEqual(['-500', '-700', '-500', '-500']);
		await waitFor(() => expect(words('Groceries')).toMatch(/220\.00/));
		for (const button of screen.getAllByRole('button')) expect(button).toBeEnabled();
		expect(backend.sent).toHaveLength(2);
	});

	it('keeps the focus in the month after "Try again"', async () => {
		addMonth();
		await openBudget('/budgets', 'December 2026', true);
		const form = await openForm(INCLUDE);
		await fillIn(form, '600', 'Only December');
		const release = backend.hold('PUT', /./);
		await press('Save', form);
		await waitFor(() => expect(backend.sent).toHaveLength(1));
		await openBudget('/budgets?month=2026-11', 'November 2026', true);
		backend.offlineAfterSave = true;
		release();
		const again = await screen.findByRole('button', { name: 'Try again' });
		await settle();

		backend.offline = backend.offlineAfterSave = false;
		again.focus(); // as pressing it does in a browser
		await press('Try again');
		await waitFor(() => expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull());
		await settle();
		const heading = screen.getByRole('heading', { level: 2, name: 'November 2026' });
		const { activeElement } = document;
		expect(activeElement).not.toBe(document.body);
		expect(heading.closest('main')).toContainElement(activeElement as HTMLElement);
		expect(activeElement, 'not just the whole page').not.toBe(heading.closest('main'));
	});

	const REASON = 'The disk is full';

	/** That it is said once why the target wasn't saved, and which one. */
	async function expectTold(name: string, reason: string): Promise<void> {
		const alerts = () => screen.queryAllByRole('alert').map(textOf);
		const said = () => alerts().filter((alert) => alert.includes(reason));
		await waitFor(() => expect(said(), alerts().join()).toHaveLength(1));
		await settle();
		expect(said()).toHaveLength(1);
		expect(said()[0]!.replace(reason, '')).toContain(name);
	}

	// With the app's layout, which tells what wasn't saved on whichever page someone is.
	it.each([
		{ what: 'a change', opener: 'Edit budget for Groceries', button: 'Save', reason: REASON },
		{ what: 'removing', opener: 'Edit budget for Groceries', button: 'Remove from budget' },
		{ what: 'a new one', opener: 'Add to budget', button: 'Save', reason: REASON },
		{
			what: 'a change without an answer',
			opener: 'Edit budget for Groceries',
			button: 'Save',
			reason: "Couldn't reach the app"
		}
	])(
		'says there what was not saved, and why: $what',
		async ({ opener, button, reason = REASON }) => {
			addMonth();
			budget.addTarget(GROCERIES, '-500', '2026-10');
			await openBudget('/budgets', 'December 2026', true);
			const isNew = opener === 'Add to budget';
			const form = await openForm(opener);
			if (isNew) await choose(field('What for', form), 'Clothes');
			await fillIn(form, '600', 'Only December');
			const release = backend.hold('PUT', /./);
			await press(button, form);
			await waitFor(() => expect(backend.sent).toHaveLength(1));

			await openBudget('/budgets?month=2026-11', 'November 2026', true);
			expect(screen.queryByRole('alert')).toBeNull();
			if (reason === REASON) backend.failNext('PUT', /./, reason);
			else backend.offline = true;
			release();

			await expectTold(isNew ? 'Clothes' : 'Groceries', reason);
			backend.offline = false;
			expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('November 2026');
			expect(backend.saved).toEqual([]);
			const claimed = statusText().replace(/It isn't clear whether[^.]*\./, '');
			expect(claimed).not.toMatch(/saved|removed|The target for/i);
		}
	);

	it('says it there also when the save fails while that month is still loading', async () => {
		addMonth();
		await openBudget('/budgets', 'December 2026', true);
		const form = await openForm(INCLUDE);
		await fillIn(form, '600', 'Only December');
		const release = backend.hold('PUT', /./);
		await press('Save', form);
		await waitFor(() => expect(backend.sent).toHaveLength(1));

		const show = await prepare('/budgets?month=2026-11', true);
		backend.failNext('PUT', /./, REASON);
		release();
		await settle();
		await show();

		await screen.findByRole('heading', { level: 2, name: 'November 2026' });
		await expectTold('Groceries', REASON);
	});
});
