import { navigating } from '$app/state';
import type { Failure } from './data';

/**
 * What wasn't saved, and wasn't told where it was asked for: someone had moved on by then. It stays
 * until they have seen it, on whichever page they are.
 */

interface Unsaved {
	/** Such as "Whole Foods, Dec 1 wasn't changed to Household". */
	what: string;
	reason: string;
}

/** What someone tried to do, such as "Whole Foods, Dec 1" and "changed to Household". */
interface Attempt {
	title: string;
	done: string;
}

let unsaved = $state.raw<Unsaved[]>([]);

export function listUnsaved(): Unsaved[] {
	return unsaved;
}

export function clearUnsaved(): void {
	unsaved = [];
}

/**
 * Tell why a save failed. `showHere` does that next to what was changed, unless that is gone, or
 * about to be because another page or search is loading.
 */
export function tellFailure(
	isGone: boolean,
	{ title, done }: Attempt,
	{ reason, isUnclear }: Pick<Failure, 'reason' | 'isUnclear'>,
	showHere: (reason: string) => void
): void {
	if (isGone || navigating.to) {
		const what = `${title} ${isUnclear ? 'may not have been' : "wasn't"} ${done}`;
		unsaved = [...unsaved, { what, reason }];
	} else {
		showHere(reason);
	}
}
