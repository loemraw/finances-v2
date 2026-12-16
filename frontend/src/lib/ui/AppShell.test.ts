import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { createRawSnippet } from 'svelte';
import { beforeEach, describe, expect, it } from 'vitest';
import { initTheme } from '$lib/design/theme.svelte';
import { AppShell } from './index';

function contentSnippet(text: string) {
	return createRawSnippet(() => ({
		render: () => `<p>${text}</p>`
	}));
}

describe('AppShell', () => {
	beforeEach(() => {
		window.localStorage.clear();
		document.documentElement.removeAttribute('data-theme');
		initTheme();
	});

	it('renders skip link, semantic landmarks, primary/utility navigation, and stable attributes', () => {
		const { container } = render(AppShell, {
			props: {
				currentPath: '/',
				class: 'extra-shell',
				children: contentSnippet('Home body')
			}
		});

		const shell = container.querySelector('[data-ui="app-shell"]');
		expect(shell).toHaveClass('ui-app-shell', 'extra-shell');

		const skipLink = screen.getByRole('link', { name: 'Skip to main content' });
		expect(skipLink).toHaveAttribute('href', '#main-content');
		expect(skipLink).toHaveClass('ui-skip-link');
		expect(skipLink).toHaveAttribute('data-ui', 'skip-link');

		const main = screen.getByRole('main');
		expect(main).toHaveAttribute('id', 'main-content');
		expect(main).toHaveAttribute('tabindex', '-1');
		expect(main).toHaveClass('ui-main');
		expect(main).toHaveAttribute('data-ui', 'main');
		expect(main).toHaveTextContent('Home body');

		const brand = screen.getByRole('link', { name: 'finances-v2' });
		expect(brand).toHaveAttribute('href', '/');
		expect(brand).toHaveClass('ui-topbar__brand');
		expect(brand).toHaveAttribute('data-ui', 'brand-link');

		const primaryNav = screen.getByRole('navigation', { name: 'Primary' });
		expect(primaryNav).toHaveClass('ui-topbar__nav');
		expect(primaryNav).toHaveAttribute('data-ui', 'primary-nav');

		expect(within(primaryNav).getByRole('link', { name: 'Transactions' })).toHaveAttribute(
			'href',
			'/transactions'
		);
		expect(within(primaryNav).getByRole('link', { name: 'Budgets' })).toHaveAttribute(
			'href',
			'/budgets'
		);

		const utils = container.querySelector('[data-ui="utility-nav"]');
		expect(utils).toHaveClass('ui-topbar__utils');
		expect(
			within(utils as HTMLElement).getByRole('button', { name: 'Theme: System' })
		).toBeVisible();
		expect(within(utils as HTMLElement).getByRole('link', { name: 'Settings' })).toHaveAttribute(
			'href',
			'/settings'
		);

		expect(container.querySelector('#mobile-nav-panel')).toBeNull();
	});

	it('marks active primary and settings links with aria-current and data-active', async () => {
		const { rerender } = render(AppShell, {
			props: {
				currentPath: '/transactions',
				children: contentSnippet('Body')
			}
		});

		const transactionsLink = screen.getByRole('link', { name: 'Transactions' });
		const budgetsLink = screen.getByRole('link', { name: 'Budgets' });
		const settingsLink = screen.getByRole('link', { name: 'Settings' });

		expect(transactionsLink).toHaveAttribute('aria-current', 'page');
		expect(transactionsLink).toHaveAttribute('data-active', 'true');
		expect(budgetsLink).not.toHaveAttribute('aria-current');
		expect(budgetsLink).not.toHaveAttribute('data-active');
		expect(settingsLink).not.toHaveAttribute('aria-current');

		await rerender({
			currentPath: '/transactions/42',
			children: contentSnippet('Body')
		});
		expect(transactionsLink).toHaveAttribute('aria-current', 'page');

		await rerender({
			currentPath: '/settings',
			children: contentSnippet('Body')
		});
		expect(transactionsLink).not.toHaveAttribute('aria-current');
		expect(settingsLink).toHaveAttribute('aria-current', 'page');
		expect(settingsLink).toHaveAttribute('data-active', 'true');
	});

	it('opens mobile menu, highlights active link, and closes on mobile link click', async () => {
		const { container } = render(AppShell, {
			props: {
				currentPath: '/budgets',
				children: contentSnippet('Body')
			}
		});

		const menuButton = screen.getByRole('button', { name: 'Menu' });
		expect(menuButton).toHaveAttribute('aria-expanded', 'false');
		expect(menuButton).toHaveAttribute('aria-controls', 'mobile-nav-panel');
		expect(menuButton).toHaveAttribute('data-state', 'closed');

		await fireEvent.click(menuButton);

		expect(menuButton).toHaveAttribute('aria-expanded', 'true');
		expect(menuButton).toHaveAttribute('data-state', 'open');

		const panel = container.querySelector('#mobile-nav-panel') as HTMLElement | null;
		expect(panel).not.toBeNull();
		expect(panel).toHaveClass('ui-topbar__mobile-panel');
		expect(panel).toHaveAttribute('data-ui', 'mobile-menu');
		expect(panel).toHaveAttribute('data-state', 'open');

		const mobileBudgets = within(panel!).getByRole('link', { name: 'Budgets' });
		expect(mobileBudgets).toHaveAttribute('aria-current', 'page');
		expect(mobileBudgets).toHaveAttribute('data-active', 'true');

		const mobileTransactions = within(panel!).getByRole('link', { name: 'Transactions' });
		expect(mobileTransactions).not.toHaveAttribute('aria-current');

		expect(within(panel!).getByRole('link', { name: 'Settings' })).toHaveAttribute(
			'href',
			'/settings'
		);
		expect(within(panel!).getByRole('button', { name: 'Theme: System' })).toBeInTheDocument();

		mobileTransactions.addEventListener('click', (event) => event.preventDefault());
		await fireEvent.click(mobileTransactions);
		expect(container.querySelector('#mobile-nav-panel')).toBeNull();
		expect(menuButton).toHaveAttribute('aria-expanded', 'false');
	});

	it('closes mobile menu on Escape and restores focus to the Menu button', async () => {
		const { container } = render(AppShell, {
			props: {
				currentPath: '/',
				children: contentSnippet('Body')
			}
		});

		const menuButton = screen.getByRole('button', { name: 'Menu' });
		await fireEvent.click(menuButton);

		const panel = container.querySelector('#mobile-nav-panel') as HTMLElement;
		const mobileSettings = within(panel).getByRole('link', { name: 'Settings' });
		mobileSettings.focus();
		expect(mobileSettings).toHaveFocus();

		await fireEvent.keyDown(window, { key: 'Escape' });

		expect(container.querySelector('#mobile-nav-panel')).toBeNull();
		expect(menuButton).toHaveAttribute('aria-expanded', 'false');
		expect(menuButton).toHaveFocus();
	});

	it('closes mobile menu automatically when currentPath changes', async () => {
		const { container, rerender } = render(AppShell, {
			props: {
				currentPath: '/',
				children: contentSnippet('Body')
			}
		});

		const menuButton = screen.getByRole('button', { name: 'Menu' });
		await fireEvent.click(menuButton);
		expect(container.querySelector('#mobile-nav-panel')).not.toBeNull();

		await rerender({
			currentPath: '/transactions',
			children: contentSnippet('Body')
		});

		expect(container.querySelector('#mobile-nav-panel')).toBeNull();
		expect(menuButton).toHaveAttribute('aria-expanded', 'false');
	});

	it('closes mobile menu when Menu button is clicked a second time', async () => {
		const { container } = render(AppShell, {
			props: {
				currentPath: '/',
				children: contentSnippet('Body')
			}
		});

		const menuButton = screen.getByRole('button', { name: 'Menu' });
		await fireEvent.click(menuButton);
		expect(container.querySelector('#mobile-nav-panel')).not.toBeNull();
		expect(menuButton).toHaveAttribute('aria-expanded', 'true');

		await fireEvent.click(menuButton);
		expect(container.querySelector('#mobile-nav-panel')).toBeNull();
		expect(menuButton).toHaveAttribute('aria-expanded', 'false');
		expect(menuButton).toHaveAttribute('data-state', 'closed');
	});

	it('closes mobile menu when the brand link is clicked', async () => {
		const { container } = render(AppShell, {
			props: {
				currentPath: '/',
				children: contentSnippet('Body')
			}
		});

		const menuButton = screen.getByRole('button', { name: 'Menu' });
		await fireEvent.click(menuButton);
		expect(container.querySelector('#mobile-nav-panel')).not.toBeNull();

		const brandLink = screen.getByRole('link', { name: 'finances-v2' });
		brandLink.addEventListener('click', (event) => event.preventDefault());
		await fireEvent.click(brandLink);

		expect(container.querySelector('#mobile-nav-panel')).toBeNull();
		expect(menuButton).toHaveAttribute('aria-expanded', 'false');
	});

	it('does not steal focus when Escape is pressed while mobile menu is closed', async () => {
		render(AppShell, {
			props: {
				currentPath: '/',
				children: contentSnippet('Body')
			}
		});

		const brandLink = screen.getByRole('link', { name: 'finances-v2' });
		const menuButton = screen.getByRole('button', { name: 'Menu' });
		brandLink.focus();
		expect(brandLink).toHaveFocus();

		await fireEvent.keyDown(window, { key: 'Escape' });

		expect(brandLink).toHaveFocus();
		expect(menuButton).not.toHaveFocus();
	});

	it('closes mobile menu automatically when viewport crosses to desktop breakpoint', async () => {
		const listeners = new Set<(event: MediaQueryListEvent) => void>();
		const originalMatchMedia = window.matchMedia;
		Object.defineProperty(window, 'matchMedia', {
			configurable: true,
			writable: true,
			value: (query: string) => ({
				matches: false,
				media: query,
				onchange: null,
				addEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) => {
					listeners.add(listener);
				},
				removeEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) => {
					listeners.delete(listener);
				},
				addListener: () => {},
				removeListener: () => {},
				dispatchEvent: () => true
			})
		});

		try {
			const { container } = render(AppShell, {
				props: {
					currentPath: '/',
					children: contentSnippet('Body')
				}
			});

			const menuButton = screen.getByRole('button', { name: 'Menu' });
			await fireEvent.click(menuButton);
			expect(container.querySelector('#mobile-nav-panel')).not.toBeNull();

			for (const listener of listeners) {
				listener({ matches: true, media: '(min-width: 768px)' } as MediaQueryListEvent);
			}

			// Flush microtask queue so Svelte applies state updates.
			await Promise.resolve();
			expect(container.querySelector('#mobile-nav-panel')).toBeNull();
			expect(menuButton).toHaveAttribute('aria-expanded', 'false');
		} finally {
			Object.defineProperty(window, 'matchMedia', {
				configurable: true,
				writable: true,
				value: originalMatchMedia
			});
		}
	});
});
