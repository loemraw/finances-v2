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
