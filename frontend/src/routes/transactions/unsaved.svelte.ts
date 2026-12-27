import { navigating } from '$app/state';
import { withoutId } from './composer/hidden';
import type { Failure } from './data';
import { forgetTexts, hold, keepText, keptText, tidy } from './kept.svelte';
import { clearForm } from './new/form.svelte';

/**
 * What wasn't saved, and wasn't told where it was asked for: someone had moved on by then. It stays
 * until they have seen it, on whichever page they are.
 */

export interface Told {
	/** Such as `Whole Foods, Dec 1 wasn't changed to "Household".` */
	what: string;
	reason: string;
	/** What was typed, if that has no other place any more. */
	typed?: string;
}

/** What someone tried to do, such as "Whole Foods, Dec 1" and `changed to "Household"`. */
interface Attempt {
	title: string;
	done: string;
}

/** Its name among what keeps the tab from closing. */
const NOTICE = 'unsaved';

let unsaved = $state.raw<Told[]>([]);

export function listUnsaved(): Told[] {
	return unsaved;
}

export function dismissUnsaved(): void {
	unsaved = [];
	hold(NOTICE, false);
}

/** Nobody can get back to what was typed for a transaction that's gone, so it's shown here. */
export function tellGone(id: string): void {
	const kept = keptText(id);
	if (!kept) {
		return;
	}
	const { title, entry, text } = kept;
	if (tidy(text) !== tidy(entry.text)) {
		const told = {
			what: `${title}:`,
			reason: "This isn't in your books any more, so your change wasn't saved.",
			typed: withoutId(text, id)
		};
		unsaved = [...unsaved, told];
		hold(NOTICE, true);
	}
	keepText(id, null);
}

/** Forget this and everything that's typed and kept, as a new tab does. */
export function clearUnsaved(): void {
	dismissUnsaved();
	forgetTexts();
	clearForm();
}

/**
 * Tell why a save failed. `showHere` does that next to what was changed, unless that is gone, or
 * about to be because another page or search is loading.
 */
export function tellFailure(
	isGone: boolean,
	{ title, done }: Attempt,
	{ reason, isUnclear }: Failure,
	showHere: (told: Told) => void
): void {
	const tell = (who: string): Told => ({
		what: `${who} ${isUnclear ? 'may not have been' : "wasn't"} ${done}.`,
		reason
	});
	if (isGone || navigating.to) {
		unsaved = [...unsaved, tell(title)];
	} else {
		showHere(tell('This'));
	}
}
