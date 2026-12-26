import { describe, expect, it } from 'vitest';
import { placeName, upFrom } from './navigation';

describe('upFrom', () => {
	it.each([
		['/accounts/5/edit', '/accounts/5'],
		['/accounts/5', '/accounts'],
		['/accounts/new', '/accounts'],
		['/accounts', null],
		['/', null],
		['/accounts/5/edit/', '/accounts/5'],
		['/accounts/5/', '/accounts'],
		['/accounts/', null],
		// An account's id is encoded, whatever is in it.
		[
			'/accounts/Assets%3AAlly%20Bank%3ACash%2FWallet/edit',
			'/accounts/Assets%3AAlly%20Bank%3ACash%2FWallet'
		],
		['/accounts/Assets%3ACash%2FWallet', '/accounts'],
		['/history', null]
	])('goes from %s to %s', (from, to) => {
		expect(upFrom(from)).toBe(to);
	});
});

describe('placeName', () => {
	it.each([
		['/accounts', 'All accounts'],
		['/accounts/5', 'Account'],
		['/accounts/Assets%3AAlly%20Bank%3AChecking', 'Account'],
		['/nowhere/5', 'Back']
	])('calls %s "%s"', (address, name) => {
		expect(placeName(address)).toBe(name);
	});
});

/** An address of each page there is, such as `/accounts/5/edit` for `accounts/[id]/edit`. */
// One that only leads to another page has a `+page.ts` alone.
const files = Object.keys(
	import.meta.glob(['/src/routes/**/+page.svelte', '/src/routes/**/+page.ts'])
);
const all = files.map((file) => {
	const folders = file.split('/').slice(3, -1);
	const parts = folders
		.filter((folder) => !/^\(.*\)$/.test(folder)) // groups, which aren't part of the address
		.map((folder) => folder.replace(/\[+.*?\]+/g, '5'));
	return `/${parts.join('/')}`;
});
const addresses = [...new Set(all)];
const depth = (address: string) => address.split('/').filter(Boolean).length;
const below = addresses.filter((address) => depth(address) > 1);

describe('the pages', () => {
	it('are found', () => {
		expect(addresses).toContain('/');
		expect(below).not.toEqual([]);
	});

	it.each(below)('have a page with a name of its own one level up from %s', (address) => {
		const up = upFrom(address);
		expect(addresses).toContain(up);
		expect(depth(up!)).toBe(depth(address) - 1);
		expect(placeName(up!).trim()).not.toBe('');
		expect(placeName(up!)).not.toBe('Back');
	});

	it.each(addresses.filter((address) => depth(address) <= 1))(
		'have nothing above %s',
		(address) => {
			expect(upFrom(address)).toBeNull();
		}
	);
});
