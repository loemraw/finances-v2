import { SvelteMap } from 'svelte/reactivity';
import type { Entry } from './data';

/**
 * What was typed and isn't saved, for as long as the tab is open. Closing a row or going to another
 * page takes the fields away, but not this. The form for a new transaction has its own.
 */

export interface Kept {
	/** The transaction, such as "Whole Foods, Dec 1", for when it's gone. */
	title: string;
	/** What it was typed over. */
	entry: Entry;
	text: string;
	/** The categories to add with it. */
	added: string[];
}

const texts = new SvelteMap<string, Kept>();

export function keptText(id: string): Kept | undefined {
	return texts.get(id);
}

/** The transactions that something is kept for. */
export const keptIds = (): string[] => [...texts.keys()];

/** Keep what's typed for a transaction, or nothing any more. */
export function keepText(id: string, kept: Kept | null): void {
	if (kept) {
		texts.set(id, kept);
	} else {
		texts.delete(id);
	}
	hold(id, kept !== null);
}

/** A text was saved. What was typed since then goes on from there. */
export function settleText(id: string, saved: string, entry: Entry): void {
	const kept = texts.get(id);
	if (kept) {
		keepText(id, kept.text === saved ? null : { ...kept, entry });
	}
}

/** Without spaces at the ends of the lines, such as those after an account without an amount. */
export const tidy = (typed: string): string => typed.replace(/[ \t]+$/gm, '');

/** Forget every text. */
export function forgetTexts(): void {
	[...texts.keys()].forEach((id) => keepText(id, null));
}

let held: string[] = [];

/** Have the browser ask before the tab closes or loads again, while something isn't saved. */
export function hold(what: string, isUnsaved: boolean): void {
	held = held.filter((other) => other !== what).concat(isUnsaved ? what : []);
	if (held.length > 0) {
		window.addEventListener('beforeunload', ask);
	} else {
		window.removeEventListener('beforeunload', ask);
	}
}

function ask(event: BeforeUnloadEvent): void {
	event.preventDefault();
}
