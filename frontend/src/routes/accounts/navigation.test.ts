import { isRedirect } from '@sveltejs/kit';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { createRawSnippet, tick } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { navigating, visit, visitNowhere } from './testing/fake-kit.svelte';
import { destinations, expectLeadsTo, linksAbove, prepare, statusText } from './testing/harness';

async function renderLayout(): Promise<void> {
	const { default: Layout } = await import('../+layout.svelte');
	render(Layout, {
		props: {
			params: {},
			data: { alerts: [] },
			children: createRawSnippet(() => ({ render: () => '<p>Body</p>' }))
		}
	});
}

it('puts Accounts first in the main navigation, on desktop and phone', async () => {
	visit('/accounts/Assets%3AVisa');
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

it('has a way to the history from every page, on desktop and phone', async () => {
	visit('/accounts');
	await renderLayout();
	const history = () => screen.getAllByRole('link', { name: 'History' });
	expectLeadsTo(history()[0]!, '/history');
	const before = history().length;

	await fireEvent.click(screen.getByRole('button', { name: 'Menu' }));

	expect(history().length).toBeGreaterThan(before);
	for (const link of history()) expectLeadsTo(link, '/history');
});

it('goes from / to Accounts', async () => {
	const show = await prepare('/').catch((redirect: unknown) => redirect);
	if (isRedirect(show)) {
		expect(show.location).toBe('/accounts');
		return;
	}
	if (typeof show !== 'function') throw show;
	await show();
	await waitFor(() => expect(destinations).toEqual(['/accounts']));
});

it('has no link above the heading of the error page', async () => {
	visitNowhere('/accounts/Assets%3AVisa/nowhere');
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

		const arrive = await start('/accounts/Assets%3AVisa');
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
		for (const path of ['/accounts/Assets%3AVisa', '/accounts/Assets%3AVisa/edit', '/accounts']) {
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
