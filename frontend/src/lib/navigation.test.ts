import { describe, expect, it } from 'vitest';
import { upFrom } from './navigation';

describe('upFrom', () => {
	it.each([
		['/accounts/5/edit', '/accounts/5'],
		['/accounts/5', '/accounts'],
		['/accounts/new', '/accounts'],
		['/accounts', null],
		['/', null],
		['/accounts/5/edit/', '/accounts/5'],
		['/accounts/5/', '/accounts'],
		['/accounts/', null]
	])('goes from %s to %s', (from, to) => {
		expect(upFrom(from)).toBe(to);
	});
});

/** An address of each page there is, such as `/accounts/5/edit` for `accounts/[id]/edit`. */
const addresses = Object.keys(import.meta.glob('/src/routes/**/+page.svelte')).map((file) => {
	const folders = file.split('/').slice(3, -1);
	const parts = folders
		.filter((folder) => !/^\(.*\)$/.test(folder)) // groups, which aren't part of the address
		.map((folder) => folder.replace(/\[+.*?\]+/g, '5'));
	return `/${parts.join('/')}`;
});
const depth = (address: string) => address.split('/').filter(Boolean).length;
const below = addresses.filter((address) => depth(address) > 1);

describe('the pages', () => {
	it('are found', () => {
		expect(addresses).toContain('/');
		expect(below).not.toEqual([]);
	});

	it.each(below)('have a page one level up from %s', (address) => {
		const up = upFrom(address);
		expect(addresses).toContain(up);
		expect(depth(up!)).toBe(depth(address) - 1);
	});

	it.each(addresses.filter((address) => depth(address) <= 1))(
		'have nothing above %s',
		(address) => {
			expect(upFrom(address)).toBeNull();
		}
	);
});
