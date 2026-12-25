import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { createRawSnippet } from 'svelte';
import { expect, it, vi } from 'vitest';
import { visit, visitNowhere } from './testing/fake-kit.svelte';
import { linksAbove } from './testing/harness';

vi.mock('$app/state', async () => ({ page: (await import('./testing/fake-kit.svelte')).page }));

it('puts Accounts first in the main navigation, on desktop and phone', async () => {
	visit('/accounts/20');
	const { default: Layout } = await import('../+layout.svelte');
	render(Layout, {
		props: { children: createRawSnippet(() => ({ render: () => '<p>Body</p>' })) }
	});
	await fireEvent.click(screen.getByRole('button', { name: 'Menu' }));

	for (const name of ['Primary', 'Mobile']) {
		const links = within(screen.getByRole('navigation', { name })).getAllByRole('link');
		expect(links.slice(0, 2).map((link) => link.textContent?.trim())).toEqual([
			'Accounts',
			'Transactions'
		]);
		expect(links[0]).toHaveAttribute('href', '/accounts');
		expect(links[0]).toHaveAttribute('aria-current', 'page');
	}
});

it('has no link above the heading of the error page', async () => {
	visitNowhere('/accounts/20/nowhere');
	const { default: ErrorPage } = await import('../+error.svelte');
	render(ErrorPage);

	expect(screen.getByRole('heading', { level: 1 })).toBeVisible();
	expect(linksAbove()).toEqual([]);
});
