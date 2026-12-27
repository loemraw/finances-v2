import type { Snapshot } from '@sveltejs/kit';
import { goto, invalidateAll } from '$app/navigation';
import { navigating } from '$app/state';

/**
 * Both of these would cancel a move that has already started. The open page stays until the next
 * one is ready, so someone can click a link while a save is running, and that is where they go.
 */

/** Open the page that follows a save. */
export async function goOn(address: string): Promise<void> {
	if (!navigating.to) {
		await goto(address);
	}
}

/** Load the open page again. */
export async function reload(): Promise<void> {
	if (!navigating.to) {
		await invalidateAll();
	}
}

/** Where a link leads, and how many others that lead there come before it. */
type LeftBy = { href: string; place: number } | null;

const linksTo = (href: string) =>
	[...document.querySelectorAll<HTMLElement | SVGElement>('main a[href]')].filter(
		(link) => new URL(link.getAttribute('href') ?? '', document.baseURI).href === href
	);

/**
 * What a page exports as `snapshot`, so that Back puts the focus on the link that someone left it
 * by. If that one isn't there anymore, it goes to what `find` gives.
 */
export function backToLink(find: () => HTMLElement | null): Snapshot<LeftBy> {
	return {
		capture() {
			const { to, type } = navigating;
			if (!to || type !== 'link') {
				return null;
			}
			const { href } = to.url;
			const links = linksTo(href);
			// Safari doesn't focus a link that's clicked.
			const place = Math.max(
				links.findIndex((link) => link === document.activeElement),
				0
			);
			return links.length > 0 ? { href, place } : null;
		},
		restore(leftBy) {
			if (leftBy) {
				(linksTo(leftBy.href)[leftBy.place] ?? find())?.focus();
			}
		}
	};
}
