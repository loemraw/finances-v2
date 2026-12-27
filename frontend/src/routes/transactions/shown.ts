/**
 * The list or the month that's shown. A save can take longer than its own page stays, and whichever
 * one is there by then has to load again.
 */

/** What became of a save, for the page to say. */
export interface Outcome {
	/** A sentence without its full stop, such as "Whole Foods is reviewed". */
	text: string;
	/**
	 * It worked. If not, that's told where it was asked for, and the page only says so if it can't
	 * load again.
	 */
	isSaved: boolean;
	isNewCategory?: boolean;
	/** The page says how to take it back. */
	canUndo?: boolean;
	/** The transaction to go on from, for someone who hasn't gone on to something else. */
	focus?: string;
	/** The search that shows what was added. */
	search?: string;
}

type Refresh = (outcome: Outcome) => Promise<void>;

let refreshShown: Refresh | null = null;
let last: { at: number; outcome: Outcome } | null = null;

/**
 * Take the place of what was shown. If something was saved since this one was asked for,
 * it loads again right away. Returns how to leave.
 */
export function show(refresh: Refresh, askedAt: number): () => void {
	refreshShown = refresh;
	if (last && last.at >= askedAt) {
		void refresh({ ...last.outcome, isNewCategory: true });
	}
	return () => {
		if (refreshShown === refresh) {
			refreshShown = null;
		}
	};
}

/** Load what's shown again after a save, wherever that was started. */
export async function refreshAfter(outcome: Outcome): Promise<void> {
	last = { at: performance.now(), outcome };
	await refreshShown?.(outcome);
}

/** How someone comes back from adding a transaction. The page with the list goes on from there. */
let added: Outcome | null = null;
let isCancelled = false;

export function comeBackWith(outcome: Outcome | null): void {
	added = outcome;
	isCancelled = outcome === null;
}

export function takeAdded(): Outcome | null {
	const outcome = added;
	added = null;
	return outcome;
}

export function takeCancelled(): boolean {
	const was = isCancelled;
	isCancelled = false;
	return was;
}
