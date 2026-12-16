import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
	STORAGE_KEY,
	applyThemeAttribute,
	cycleThemeMode,
	getNextThemeMode,
	getThemeLabel,
	getThemeMode,
	initTheme,
	isThemeMode,
	readStoredTheme,
	setThemeMode
} from './theme.svelte';

describe('theme controller', () => {
	beforeEach(() => {
		window.localStorage.clear();
		document.documentElement.removeAttribute('data-theme');
		initTheme();
	});

	afterEach(() => {
		vi.restoreAllMocks();
	});

	it('validates ThemeMode values strictly', () => {
		expect(STORAGE_KEY).toBe('finances-theme');
		expect(isThemeMode('system')).toBe(true);
		expect(isThemeMode('light')).toBe(true);
		expect(isThemeMode('dark')).toBe(true);
		expect(isThemeMode('sepia')).toBe(false);
		expect(isThemeMode(null)).toBe(false);
		expect(isThemeMode(undefined)).toBe(false);
	});

	it('cycles modes in system -> light -> dark -> system order', () => {
		expect(getNextThemeMode('system')).toBe('light');
		expect(getNextThemeMode('light')).toBe('dark');
		expect(getNextThemeMode('dark')).toBe('system');
		expect(getThemeLabel('system')).toBe('System');
		expect(getThemeLabel('light')).toBe('Light');
		expect(getThemeLabel('dark')).toBe('Dark');
	});

	it('falls back to system when storage is missing or invalid', () => {
		expect(initTheme()).toBe('system');
		expect(getThemeMode()).toBe('system');
		expect(document.documentElement.hasAttribute('data-theme')).toBe(false);

		window.localStorage.setItem(STORAGE_KEY, 'invalid-mode');
		document.documentElement.setAttribute('data-theme', 'dark');

		expect(readStoredTheme()).toBe('system');
		expect(initTheme()).toBe('system');
		expect(document.documentElement.hasAttribute('data-theme')).toBe(false);
	});

	it('reads and applies stored light and dark themes on init', () => {
		window.localStorage.setItem(STORAGE_KEY, 'dark');
		expect(initTheme()).toBe('dark');
		expect(getThemeMode()).toBe('dark');
		expect(document.documentElement.getAttribute('data-theme')).toBe('dark');

		window.localStorage.setItem(STORAGE_KEY, 'light');
		expect(initTheme()).toBe('light');
		expect(getThemeMode()).toBe('light');
		expect(document.documentElement.getAttribute('data-theme')).toBe('light');
	});

	it('persists and applies attributes across full cycle', () => {
		expect(cycleThemeMode()).toBe('light');
		expect(window.localStorage.getItem(STORAGE_KEY)).toBe('light');
		expect(document.documentElement.getAttribute('data-theme')).toBe('light');

		expect(cycleThemeMode()).toBe('dark');
		expect(window.localStorage.getItem(STORAGE_KEY)).toBe('dark');
		expect(document.documentElement.getAttribute('data-theme')).toBe('dark');

		expect(cycleThemeMode()).toBe('system');
		expect(window.localStorage.getItem(STORAGE_KEY)).toBe('system');
		expect(document.documentElement.hasAttribute('data-theme')).toBe(false);
	});

	it('handles localStorage errors safely without throwing', () => {
		vi.spyOn(window.localStorage, 'getItem').mockImplementation(() => {
			throw new Error('Storage blocked');
		});
		vi.spyOn(window.localStorage, 'setItem').mockImplementation(() => {
			throw new Error('Quota exceeded');
		});

		expect(readStoredTheme()).toBe('system');
		expect(() => setThemeMode('dark')).not.toThrow();
		expect(getThemeMode()).toBe('dark');
		expect(document.documentElement.getAttribute('data-theme')).toBe('dark');

		applyThemeAttribute('system');
		expect(document.documentElement.hasAttribute('data-theme')).toBe(false);
	});
});
