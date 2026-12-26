import { navigating } from '$app/state';

/**
 * What wasn't saved, and wasn't told where it was asked for: someone had moved on by then. It stays
 * until they have seen it, on whichever page they are.
 */

interface Unsaved {
	/** Such as "Whole Foods, Dec 1 wasn't changed to Household". */
	what: string;
	reason: string;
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
	failure: Unsaved,
	showHere: (reason: string) => void
): void {
	if (isGone || navigating.to) {
		unsaved = [...unsaved, failure];
	} else {
		showHere(failure.reason);
	}
}
