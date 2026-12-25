import { expect, it } from 'vitest';

/**
 * SvelteKit can load a page's data as soon as someone points at a link to it. A save made before
 * the click would then be missing from the page, so that must stay turned off everywhere.
 */

const ATTRIBUTE = 'data-sveltekit-preload-data';

const sources = Object.entries(
	import.meta.glob<string>('/src/**/*.{html,svelte,ts,js}', {
		query: '?raw',
		import: 'default',
		eager: true
	})
).filter(([file]) => !file.endsWith('.test.ts'));

it('is turned off for the whole app in app.html', () => {
	const html = Object.fromEntries(sources)['/src/app.html'];
	expect(html).toBeDefined();
	const page = new DOMParser().parseFromString(html!, 'text/html');
	const [around, ...others] = page.querySelectorAll(`[${ATTRIBUTE}]`);
	expect(others).toEqual([]);
	expect(around?.getAttribute(ATTRIBUTE)).toBe('false');
	expect(around?.textContent).toContain('%sveltekit.body%');
});

it('is turned on by no file', () => {
	expect(sources.length).toBeGreaterThan(20);
	const setting = new RegExp(`(${ATTRIBUTE}(?!=["']false["'])|\\bpreloadData\\b)\\S*`, 'g');
	const found = sources.flatMap(([file, text]) =>
		[...text.matchAll(setting)].map(([match]) => `${file}: ${match}`)
	);
	expect(found).toEqual([]);
});
