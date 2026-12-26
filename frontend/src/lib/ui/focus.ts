import { tick } from 'svelte';

/** Move focus to the first field with an error, once the errors are shown. */
export async function focusFirstInvalid(form: HTMLElement | undefined): Promise<void> {
	await tick();
	form?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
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
