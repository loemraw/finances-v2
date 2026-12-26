import { tick } from 'svelte';

/** Move focus to the first field with an error, once the errors are shown. */
export async function focusFirstInvalid(form: HTMLElement | undefined): Promise<void> {
	await tick();
	form?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
	showErrors(form);
}

/** The space between what is shown and the edge of the window. */
const MARGIN = 8;

/**
 * Scroll just enough to show what is wrong in a form or table, together with the form's buttons. If not all of that
 * fits, it starts at the first error. Nothing happens if someone has scrolled away from the form.
 */
export function showErrors(form: HTMLElement | null | undefined): void {
	const errors = [
		...(form?.querySelectorAll('[data-invalid="true"], [data-ui="notice"][data-tone="error"]') ??
			[])
	];
	if (!form || errors.length === 0) {
		return;
	}
	// A phone's keyboard makes only this smaller. Notices at the edges of the window cover the rest.
	const height = window.visualViewport?.height ?? window.innerHeight;
	const heightOf = (selector: string) =>
		document.querySelector<HTMLElement>(selector)?.offsetHeight ?? 0;
	const highest = heightOf('.ui-unsaved') + MARGIN;
	const lowest = height - heightOf('.ui-said') - MARGIN;
	const around = form.getBoundingClientRect();
	if (around.bottom <= 0 || around.top >= height) {
		return;
	}
	const needed = [...errors, ...form.querySelectorAll('.ui-form__actions')];
	const top = Math.min(...errors.map((error) => error.getBoundingClientRect().top));
	const bottom = Math.max(...needed.map((element) => element.getBoundingClientRect().bottom));
	if (bottom > lowest || top < highest) {
		// Down until the buttons are there, or up, but never past the first error.
		window.scrollBy({ top: Math.min(Math.max(bottom - lowest, 0), top - highest) });
	}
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
