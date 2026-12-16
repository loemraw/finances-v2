export type ThemeMode = 'system' | 'light' | 'dark';

export const STORAGE_KEY = 'finances-theme';

const THEME_ORDER: readonly ThemeMode[] = ['system', 'light', 'dark'];

const THEME_LABELS: Record<ThemeMode, string> = {
	system: 'System',
	light: 'Light',
	dark: 'Dark'
};

export function isThemeMode(value: unknown): value is ThemeMode {
	return value === 'system' || value === 'light' || value === 'dark';
}

export function getNextThemeMode(current: ThemeMode): ThemeMode {
	const index = THEME_ORDER.indexOf(current);
	const nextIndex = (index + 1) % THEME_ORDER.length;
	return THEME_ORDER[nextIndex] ?? 'system';
}

export function getThemeLabel(mode: ThemeMode): string {
	return THEME_LABELS[mode];
}

export function readStoredTheme(): ThemeMode {
	if (typeof window === 'undefined') {
		return 'system';
	}
	try {
		const stored = window.localStorage.getItem(STORAGE_KEY);
		return isThemeMode(stored) ? stored : 'system';
	} catch {
		return 'system';
	}
}

export function writeStoredTheme(mode: ThemeMode): void {
	if (typeof window === 'undefined') {
		return;
	}
	try {
		window.localStorage.setItem(STORAGE_KEY, mode);
	} catch {
		// Ignore storage errors (private browsing, restricted storage, quota).
	}
}

export function applyThemeAttribute(mode: ThemeMode): void {
	if (typeof document === 'undefined') {
		return;
	}
	if (mode === 'light' || mode === 'dark') {
		document.documentElement.setAttribute('data-theme', mode);
	} else {
		document.documentElement.removeAttribute('data-theme');
	}
}

let currentMode = $state<ThemeMode>(readStoredTheme());

export function getThemeMode(): ThemeMode {
	return currentMode;
}

export function initTheme(): ThemeMode {
	const mode = readStoredTheme();
	currentMode = mode;
	applyThemeAttribute(mode);
	return mode;
}

export function setThemeMode(mode: ThemeMode): ThemeMode {
	currentMode = mode;
	applyThemeAttribute(mode);
	writeStoredTheme(mode);
	return mode;
}

export function cycleThemeMode(): ThemeMode {
	return setThemeMode(getNextThemeMode(currentMode));
}
