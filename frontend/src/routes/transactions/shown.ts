/**
 * The list that's shown. A save can take longer than its own list stays on the page, and whichever
 * list is there by then has to load again.
 */

type Refresh = (saved: string, isNewCategory: boolean) => Promise<void>;

let refreshShown: Refresh | null = null;
let last = { at: -Infinity, saved: '' };

/**
 * Take the place of the list that was shown. If something was saved since this one was asked for,
 * it loads again right away. Returns how to leave.
 */
export function show(refresh: Refresh, askedAt: number): () => void {
	refreshShown = refresh;
	if (last.at >= askedAt) {
		void refresh(last.saved, true);
	}
	return () => {
		if (refreshShown === refresh) {
			refreshShown = null;
		}
	};
}

/** Load the list that's shown again after a save, wherever that was started. */
export async function refreshAfter(saved: string, isNewCategory = false): Promise<void> {
	last = { at: performance.now(), saved };
	await refreshShown?.(saved, isNewCategory);
}
