import { today } from '$lib/input';
import { hold } from '../kept.svelte';

/**
 * What's typed in the form for a new transaction. It stays when someone goes to another page, and
 * the form shows it wherever it's opened again.
 */

const blank = () => ({ date: today(), payee: '', amount: '', account: '', target: '', note: '' });
export type Fields = ReturnType<typeof blank>;

let started = blank();
export const form = $state({ fields: blank(), isSaving: false });

const differ = (one: Fields, other: Fields) => JSON.stringify(one) !== JSON.stringify(other);

export function hasTyped(): boolean {
	return differ(form.fields, started);
}

/** Have the browser ask before the tab closes, if something is typed. */
export function holdForm(): void {
	hold('a new transaction', hasTyped());
}

/** Empty the form, as it is in a new tab. */
export function clearForm(): void {
	started = blank();
	form.fields = blank();
	holdForm();
}

/** Empty the form after a save, unless another transaction has been typed since. */
export function settleForm(saved: Fields): void {
	if (!differ(form.fields, saved)) {
		clearForm();
	}
}
