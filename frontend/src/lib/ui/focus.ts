import { tick } from 'svelte';

/** Move focus to the first field with an error, once the errors are shown. */
export async function focusFirstInvalid(form: HTMLElement | undefined): Promise<void> {
	await tick();
	form?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
}
