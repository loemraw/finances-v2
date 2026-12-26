import { screen, waitFor } from '@testing-library/svelte';
import { expect, it, vi } from 'vitest';
import { press, textOf, transactions } from '../accounts/testing/harness';
import { NO_DATE } from './testing/fake-transactions';
import { addBooks, editor, openList, openText, rewrite, WHOLE_FOODS } from './testing/helpers';

vi.mock('$lib/ui/editor', () => {
	throw new Error("The editor can't be loaded");
});

it('is edited in a plain field when the editor cannot be loaded', async () => {
	const { wholeFoods } = addBooks();
	await openList();
	const before = await openText(WHOLE_FOODS, wholeFoods);
	expect(editor()).toBeInstanceOf(HTMLTextAreaElement);
	expect(editor()).toHaveAttribute('autocapitalize', 'off');

	await rewrite('2026-12-01', '2026-13-01');
	await waitFor(() => expect(textOf(document.body)).toContain(NO_DATE), { timeout: 3000 });
	await rewrite('2026-13-01', '2026-12-02');
	await press('Save');

	const after = before.replace('2026-12-01', '2026-12-02');
	await waitFor(() => expect(transactions.textOf(wholeFoods)).toBe(after));
	expect(screen.queryByRole('alert')).toBeNull();
});
