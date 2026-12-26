import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { createRawSnippet, tick } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { navigating, visit, visitNowhere } from './testing/fake-kit.svelte';
import { linksAbove, statusText } from './testing/harness';

async function renderLayout(): Promise<void> {
	const { default: Layout } = await import('../+layout.svelte');
	render(Layout, {
		props: { children: createRawSnippet(() => ({ render: () => '<p>Body</p>' })) }
	});
}

it('puts Accounts first in the main navigation, on desktop and phone', async () => {
	visit('/accounts/20');
	await renderLayout();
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

describe('moving to another page', () => {
	beforeEach(() => {
		// The harness fakes only the date, and that choice would stick.
		vi.useRealTimers();
		vi.useFakeTimers({
			toFake: ['Date', 'performance', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval']
		});
		visit('/accounts');
	});
	afterEach(() => {
		vi.useRealTimers();
	});
	const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);

	/** Sets out for another page, and lets the layout notice before the clock moves on. */
	async function start(path: string): Promise<() => void> {
		const arrive = navigating.start(path);
		await tick();
		return arrive;
	}

	it('says "Loading…" when it takes longer than half a second, until it is over', async () => {
		await renderLayout();
		await wait(1000);
		expect(statusText()).not.toContain('Loading…');

		const arrive = await start('/accounts/20');
		await wait(450);
		expect(statusText()).not.toContain('Loading…');
		await wait(100);
		expect(statusText()).toContain('Loading…');
		expect(screen.getByText('Body')).toBeVisible();
		await wait(5000);
		expect(statusText()).toContain('Loading…');

		arrive();
		await wait(0);
		expect(statusText()).not.toContain('Loading…');
	});

	it('says nothing about quick moves, however soon they follow each other', async () => {
		await renderLayout();
		for (const path of ['/accounts/20', '/accounts/20/edit', '/accounts']) {
			const arrive = await start(path);
			await wait(300);
			expect(statusText()).not.toContain('Loading…');
			arrive();
			await wait(10);
		}
		await wait(1000);
		expect(statusText()).not.toContain('Loading…');
	});
});
