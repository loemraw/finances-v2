import { fireEvent, render, screen } from '@testing-library/svelte';
import { createRawSnippet } from 'svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { STORAGE_KEY, initTheme } from '$lib/design/theme.svelte';
import { Button, KeyValueList, Notice, PageHeader, ThemeToggle } from './index';

function textSnippet(text: string) {
	return createRawSnippet(() => ({
		render: () => `<span>${text}</span>`
	}));
}

describe('ThemeToggle', () => {
	beforeEach(() => {
		window.localStorage.clear();
		document.documentElement.removeAttribute('data-theme');
		initTheme();
	});

	it('renders current theme label and cycles system -> light -> dark -> system', async () => {
		render(ThemeToggle, { props: { class: 'extra-toggle' } });

		const button = screen.getByRole('button', { name: 'Theme: System' });
		expect(button).toHaveClass('ui-theme-toggle', 'extra-toggle');
		expect(button).toHaveAttribute('type', 'button');
		expect(button).toHaveAttribute('data-ui', 'theme-toggle');
		expect(button).toHaveAttribute('data-theme-mode', 'system');

		await fireEvent.click(button);
		expect(button).toHaveTextContent('Theme: Light');
		expect(button).toHaveAttribute('data-theme-mode', 'light');
		expect(document.documentElement).toHaveAttribute('data-theme', 'light');
		expect(window.localStorage.getItem(STORAGE_KEY)).toBe('light');

		await fireEvent.click(button);
		expect(button).toHaveTextContent('Theme: Dark');
		expect(button).toHaveAttribute('data-theme-mode', 'dark');
		expect(document.documentElement).toHaveAttribute('data-theme', 'dark');
		expect(window.localStorage.getItem(STORAGE_KEY)).toBe('dark');

		await fireEvent.click(button);
		expect(button).toHaveTextContent('Theme: System');
		expect(button).toHaveAttribute('data-theme-mode', 'system');
		expect(document.documentElement.hasAttribute('data-theme')).toBe(false);
		expect(window.localStorage.getItem(STORAGE_KEY)).toBe('system');
	});
});

describe('Button', () => {
	it('renders secondary defaults with stable classes and data attributes', async () => {
		const onclick = vi.fn();
		render(Button, {
			props: {
				class: 'custom-btn',
				onclick,
				children: textSnippet('Refresh status')
			}
		});

		const button = screen.getByRole('button', { name: 'Refresh status' });
		expect(button).toHaveClass('ui-button', 'ui-button--secondary', 'custom-btn');
		expect(button).toHaveAttribute('type', 'button');
		expect(button).toHaveAttribute('data-ui', 'button');
		expect(button).toHaveAttribute('data-variant', 'secondary');
		expect(button).not.toBeDisabled();

		await fireEvent.click(button);
		expect(onclick).toHaveBeenCalledTimes(1);
	});

	it('supports primary variant, submit type, disabled state, and ARIA props', () => {
		render(Button, {
			props: {
				variant: 'primary',
				type: 'submit',
				disabled: true,
				'aria-label': 'Save preferences',
				children: textSnippet('Save')
			}
		});

		const button = screen.getByRole('button', { name: 'Save preferences' });
		expect(button).toHaveClass('ui-button', 'ui-button--primary');
		expect(button).toHaveAttribute('type', 'submit');
		expect(button).toHaveAttribute('data-variant', 'primary');
		expect(button).toBeDisabled();
	});
});

describe('PageHeader', () => {
	it('renders title, optional lead, and optional actions snippet', () => {
		const { container } = render(PageHeader, {
			props: {
				title: 'finances-v2',
				lead: 'Local stack health and ledger status.',
				class: 'extra-header',
				actions: textSnippet('Action item')
			}
		});

		const root = container.querySelector('[data-ui="page-header"]');
		expect(root).toHaveClass('ui-page-header', 'extra-header');

		const heading = screen.getByRole('heading', { level: 1, name: 'finances-v2' });
		expect(heading).toHaveClass('ui-page-header__title');
		expect(heading).toHaveAttribute('data-ui', 'page-header-title');

		const lead = screen.getByText('Local stack health and ledger status.');
		expect(lead).toHaveClass('ui-page-header__lead');
		expect(lead).toHaveAttribute('data-ui', 'page-header-lead');

		const actions = container.querySelector('[data-ui="page-header-actions"]');
		expect(actions).toHaveClass('ui-page-header__actions');
		expect(actions).toHaveTextContent('Action item');
	});

	it('omits optional lead and actions when not provided', () => {
		const { container } = render(PageHeader, {
			props: { title: 'Budgets' }
		});

		expect(screen.getByRole('heading', { level: 1, name: 'Budgets' })).toBeInTheDocument();
		expect(container.querySelector('[data-ui="page-header-lead"]')).toBeNull();
		expect(container.querySelector('[data-ui="page-header-actions"]')).toBeNull();
	});
});

describe('Notice', () => {
	it('renders neutral tone without an implicit live-region role', () => {
		const { container } = render(Notice, {
			props: {
				class: 'extra-notice',
				children: textSnippet('Transactions is not built yet.')
			}
		});

		const notice = container.querySelector('[data-ui="notice"]');
		expect(notice).toHaveClass('ui-notice', 'ui-notice--neutral', 'extra-notice');
		expect(notice).toHaveAttribute('data-tone', 'neutral');
		expect(notice).not.toHaveAttribute('role');
		expect(notice).toHaveTextContent('Transactions is not built yet.');
	});

	it('sets role="status" for status tone and role="alert" for error tone', () => {
		render(Notice, {
			props: {
				tone: 'status',
				children: textSnippet('Checking local stack health…')
			}
		});

		const statusNotice = screen.getByRole('status');
		expect(statusNotice).toHaveClass('ui-notice', 'ui-notice--status');
		expect(statusNotice).toHaveAttribute('data-tone', 'status');

		render(Notice, {
			props: {
				tone: 'error',
				children: textSnippet('Unable to reach backend API')
			}
		});

		const errorNotice = screen.getByRole('alert');
		expect(errorNotice).toHaveClass('ui-notice', 'ui-notice--error');
		expect(errorNotice).toHaveAttribute('data-tone', 'error');
	});
});

describe('KeyValueList', () => {
	it('renders semantic definition list rows and monospace values', () => {
		const { container } = render(KeyValueList, {
			props: {
				class: 'extra-kv',
				items: [
					{ term: 'API status', value: 'ok' },
					{ term: 'Ledger HEAD commit', value: '#42', mono: true }
				]
			}
		});

		const list = container.querySelector('dl[data-ui="kv-list"]');
		expect(list).toHaveClass('ui-kv-list', 'extra-kv');

		const rows = container.querySelectorAll('[data-ui="kv-row"]');
		expect(rows).toHaveLength(2);

		const values = container.querySelectorAll('[data-ui="kv-value"]');
		expect(values[0]).toHaveTextContent('ok');
		expect(values[0]).not.toHaveClass('ui-kv-list__value--mono');
		expect(values[0]).not.toHaveAttribute('data-mono');

		expect(values[1]).toHaveTextContent('#42');
		expect(values[1]).toHaveClass('ui-kv-list__value', 'ui-kv-list__value--mono');
		expect(values[1]).toHaveAttribute('data-mono', 'true');
	});
});
