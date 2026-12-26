import { readdirSync, readFileSync } from 'node:fs';
import { fireEvent, screen } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import { addMonth, openBudget, openForm } from '../budgets/testing/helpers';
import {
	backend,
	banks,
	budget,
	choose,
	field,
	findAlert,
	open,
	openMainForm,
	pathTo,
	press,
	settle,
	type
} from './testing/harness';
import {
	addBooks,
	askToDelete,
	MARKET,
	openAdding,
	openList,
	openText,
	picker,
	WHOLE_FOODS
} from '../transactions/testing/helpers';
import { diffOf } from './testing/fake-backend';

/**
 * Buttons are always boxed, and underlined text is always a link. The tests have no layout to
 * look at, so they check what gives a button its box: the shared class, and no variant without.
 */

/** The buttons of the app's frame, which have a box of their own. */
const FRAME = ['ui-topbar__menu-button', 'ui-theme-toggle'];

function expectBoxes(): void {
	const buttons = screen.getAllByRole('button').filter((button) => button.tagName !== 'A');
	for (const button of buttons) {
		if (FRAME.some((name) => button.classList.contains(name))) continue;
		const name = button.textContent?.trim();
		expect(button, name).toHaveClass('ui-button');
		expect(button, name).not.toHaveClass('ui-button--text');
		expect(button, name).not.toHaveAttribute('data-variant', 'text');
	}
}

/** Books that give the pages every button they have. */
function addEverything() {
	const dollar = backend.addDollar();
	const etf = backend.addAsset('VTI', 'Total Market ETF');
	const days = Array.from({ length: 101 }, (_, index) =>
		new Date(Date.UTC(2026, 8, 1 + index)).toISOString().slice(0, 10)
	);
	const account = backend.addAccount({ name: 'Brokerage', bank: 'Vanguard' }, [
		[dollar, ...days.map((day, index): [string, string] => [day, String(index)])],
		[etf, ['2026-11-15', '1'], ['2026-12-15', '0']]
	]);
	const archived = backend.addAccount({ name: 'Old savings', closed: '2026-03-01' });
	for (let number = 1; number <= 50; number++) {
		// The newest is long, which starts closed.
		const added = Array.from({ length: number === 50 ? 40 : 1 }, (_, line) => `; Line ${line}`);
		const diff = diffOf('2026.journal', { added });
		backend.addChange({ at: '2026-12-01T12:00:00Z', message: `Change ${number}`, diff });
	}
	return { account, archived };
}

describe('every button has a box', () => {
	it.each(['/accounts', '/accounts?by=asset'])('in the list at %s', async (path) => {
		addEverything();
		await open(path, true);
		expectBoxes();
		const archived = screen.queryByRole('button', { name: 'Show 1 archived account' });
		if (archived) await fireEvent.click(archived);
		expectBoxes();
	});

	it('when choosing the main asset', async () => {
		addEverything();
		backend.main = null;
		await open('/accounts');
		expectBoxes();
		await openMainForm();
		expectBoxes();
	});

	it("on an account's page", async () => {
		const { account } = addEverything();
		await open(pathTo(account, '?holding=USD'));
		await screen.findByRole('form', { name: 'Update USD' });
		await press('Show 1 empty holding');
		expectBoxes();

		await press('Cancel');
		await press('Add holding');
		const form = await screen.findByRole('form', { name: 'Add holding' });
		await choose(field("What's in it?", form), 'Something new…');
		expectBoxes();

		await press('Cancel');
		await press('Delete entry for Dec 10, 2026');
		await screen.findByRole('button', { name: 'Keep entry' });
		expectBoxes();
	});

	it('after a save without a refresh', async () => {
		const { account } = addEverything();
		await open(pathTo(account));
		await press('Update USD');
		await type(field('Quantity'), '5');
		backend.offlineAfterSave = true;
		await press('Save');
		await screen.findByRole('button', { name: 'Try again' });
		expectBoxes();
	});

	it('when adding, editing and unarchiving', async () => {
		const { account, archived } = addEverything();
		for (const path of ['/accounts/new', pathTo(account, '/edit'), pathTo(archived)]) {
			await open(path);
			await settle();
			expectBoxes();
		}
	});

	it('in the budget and the form for a target', async () => {
		addMonth();
		budget.addTarget('Expenses:Groceries', '-600', '2026-12');
		await openBudget();
		expectBoxes();
		await openForm('Change target for Groceries', 'Target for Groceries');
		expectBoxes();
	});

	it('in the history', async () => {
		addEverything();
		await open('/history');
		await settle();
		expectBoxes();
	});

	it('on the page of the banks, with each form open', async () => {
		const problem = { message: 'Log in again.', url: 'https://bridge.example' };
		banks.addConnection([banks.accountAt('Chase', 'Sapphire', '450.25')], { problem });
		await open('/banks');
		const forms = {
			'Use a new token': 'Use this token',
			Disconnect: 'Keep it',
			'Connect SimpleFIN': 'Connect'
		};
		for (const [opener, button] of Object.entries(forms)) {
			await press(opener);
			await screen.findByRole('button', { name: button });
			expectBoxes();
		}
	});

	it("on an account's page when the bank disagrees", async () => {
		const { account } = addEverything();
		banks.addConnection([banks.accountAt('Vanguard', 'Brokerage', '7', { account })]);
		await open(pathTo(account));
		await screen.findByRole('button', { name: 'Record it' });
		expectBoxes();
	});

	it('in the transactions, their details and the form for a new one', async () => {
		const { wholeFoods } = addBooks();
		await openList('/transactions?q=whole');
		await screen.findByRole('button', { name: 'Mark all 2 as reviewed' });
		await openText(WHOLE_FOODS, wholeFoods);
		expectBoxes();
		await askToDelete();
		await choose(picker(MARKET), 'Something new…');
		await screen.findByLabelText('Name');
		expectBoxes();

		await openAdding({});
		expectBoxes();
	});

	it('when nothing could be loaded', async () => {
		backend.offline = true;
		await open('/accounts');
		await findAlert("Couldn't reach the app");
		expectBoxes();
	});
});

describe('the styles', () => {
	// From the disk, because Vitest makes every imported stylesheet empty.
	const folder = 'src/lib/design';
	const styles = readdirSync(folder)
		.filter((file) => file.endsWith('.css'))
		.map((file): [string, string] => [file, readFileSync(`${folder}/${file}`, 'utf8')]);
	const code = Object.entries(
		import.meta.glob<string>('/src/**/*.{svelte,ts}', {
			query: '?raw',
			import: 'default',
			eager: true
		})
	).filter(([file]) => !file.endsWith('.test.ts'));

	it('have no button that is only text', () => {
		expect(styles.map(([, text]) => text).join()).toContain('.ui-button {');
		expect(code.length).toBeGreaterThan(20);
		const withText = [
			...styles.filter(([, text]) => /ui-button--text|data-variant=['"]?text/.test(text)),
			...code.filter(([, text]) => /<Button\b[^>]*\bvariant=["'{\s]*text\b/.test(text))
		];
		expect(withText.map(([file]) => file)).toEqual([]);
	});

	it('underline no button, and take the box from none', () => {
		const bare = /text-decoration[^;]*underline|border(-\w+)*:[^;]*(none|\b0\b|transparent)/;
		const found = styles.flatMap(([file, text]) =>
			[...text.replace(/\/\*[^]*?\*\//g, '').matchAll(/([^{}]*\.ui-button[^{}]*)\{([^{}]*)\}/g)]
				.filter(([, , rules]) => bare.test(rules!))
				.map(([, selector]) => `${file}: ${selector!.trim()}`)
		);
		expect(found).toEqual([]);
	});
});
