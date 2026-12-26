import { tick } from 'svelte';

/** Move focus to the first field with an error, once the errors are shown. */
export async function focusFirstInvalid(form: HTMLElement | undefined): Promise<void> {
	await tick();
	form?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
}

/** Move focus to an element if it was on something that is gone from the page by now. */
export async function focusLost(find: () => HTMLElement | null | undefined): Promise<void> {
	await tick();
	const { activeElement } = document;
	if (activeElement === null || activeElement === document.body) {
		find()?.focus();
	}
}

/**
 * Focus the field that a form starts on. When the app opens or moves to another page, SvelteKit
 * then resets the focus, unless a field has `autofocus`.
 */
export function startOn(field: HTMLInputElement | HTMLSelectElement | null | undefined): void {
	if (field) {
		field.autofocus = true;
		field.focus();
	}
}
