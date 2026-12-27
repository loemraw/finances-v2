/** How tests read and type in `TextEditor`, whose text isn't the value of an ordinary field. */

import { fireEvent } from '@testing-library/svelte';
import { EditorView } from '@codemirror/view';
import { vi } from 'vitest';

function viewOf(element: HTMLElement): EditorView {
	const view = EditorView.findFromDOM(element);
	if (!view) throw new Error('This is no editor');
	return view;
}

/** The text in an editor, or in the plain field that takes its place. */
export function textIn(element: HTMLElement): string {
	if (element instanceof HTMLTextAreaElement) return element.value;
	return viewOf(element).state.doc.toString();
}

/** Types something in place of a part of the text, and leaves the cursor behind it. */
function typeInstead(
	element: HTMLElement,
	from: number,
	to: number,
	text: string,
	how = 'input.paste'
): void {
	element.focus();
	if (element instanceof HTMLTextAreaElement) {
		element.setRangeText(text, from, to, 'end');
		element.dispatchEvent(new InputEvent('input', { bubbles: true }));
		return;
	}
	const view = viewOf(element);
	const insert = () =>
		view.state.update({
			changes: { from, to, insert: text },
			selection: { anchor: from + text.length },
			userEvent: how
		});
	// As with real keys, whatever listens for typing comes first.
	const handlers = how === 'input.type' ? view.state.facet(EditorView.inputHandler) : [];
	if (!handlers.some((handle) => handle(view, from, to, text, insert))) view.dispatch(insert());
}

/** Selects some words, which are in the text once, or puts the cursor so many letters into them. */
export function select(element: HTMLElement, words: string, at?: number): void {
	const from = placeOf(element, words) + (at ?? 0);
	const to = at === undefined ? from + words.length : from;
	element.focus();
	viewOf(element).dispatch({ selection: { anchor: from, head: to }, userEvent: 'select' });
}

/** Puts the cursor at the end of a line, from 1, as the End key does. */
export function goToEndOf(element: HTMLElement, line: number): void {
	const view = viewOf(element);
	element.focus();
	view.dispatch({ selection: { anchor: view.state.doc.line(line).to }, userEvent: 'select' });
}

/** What is selected. */
export function selectedIn(element: HTMLElement): string {
	const { state } = viewOf(element);
	return state.sliceDoc(state.selection.main.from, state.selection.main.to);
}

/**
 * Clicks so many times in quick succession, so many letters into some words. Nothing has a place
 * on the screen here, so the editor is told which letter the mouse is at.
 */
export async function clickIn(
	element: HTMLElement,
	words: string,
	at: number,
	times: number
): Promise<void> {
	const view = viewOf(element);
	const pos = placeOf(element, words) + at;
	const spies = [
		vi.spyOn(view, 'posAtCoords').mockReturnValue(pos),
		vi.spyOn(view, 'posAndSideAtCoords').mockReturnValue({ pos, assoc: 1 })
	];
	const line = element.children[view.state.doc.lineAt(pos).number - 1]!;
	for (let detail = 1; detail <= times; detail++) {
		const mouse = { button: 0, buttons: 1, detail, clientX: 5, clientY: 5 };
		await fireEvent.mouseDown(line, mouse);
		await fireEvent.mouseUp(line, { ...mouse, buttons: 0 });
		await fireEvent.click(line, mouse);
		if (detail === 2) await fireEvent.dblClick(line, mouse);
	}
	for (const spy of spies) spy.mockRestore();
}

/** The lines as they can be seen, without what is said at their ends. */
export function seenIn(element: HTMLElement): string[] {
	const copy = element.cloneNode(true) as HTMLElement;
	for (const label of copy.querySelectorAll('[data-ui="editor-label"]')) label.remove();
	return [...copy.children].map((line) => line.textContent);
}

/** Types over all of the text. */
export function typeOver(element: HTMLElement, text: string): void {
	typeInstead(element, 0, textIn(element).length, text);
}

/** What its line has before the cursor. */
export function beforeCursor(element: HTMLElement): string {
	const { doc, selection } = viewOf(element).state;
	const { head } = selection.main;
	return doc.sliceString(doc.lineAt(head).from, head);
}

/** Types where the cursor is, letter by letter and over what is selected. */
export function typeHere(element: HTMLElement, text: string): void {
	for (const letter of text) {
		const { from, to } = viewOf(element).state.selection.main;
		typeInstead(element, from, to, letter, 'input.type');
	}
}

/** Types over some words, which are in the text once, and changes nothing else. */
export function retype(element: HTMLElement, words: string, others: string): void {
	const from = placeOf(element, words);
	typeInstead(element, from, from + words.length, others);
}

function placeOf(element: HTMLElement, words: string): number {
	const [before = '', ...after] = textIn(element).split(words);
	if (after.length !== 1) throw new Error(`"${words}" isn't in the text once`);
	return before.length;
}

/**
 * What is said at the ends of the lines, by their number from 1, without what is hidden. A space
 * that keeps an amount and its asset on one line reads as any other.
 */
export function labelsIn(element: HTMLElement): Record<number, string> {
	const said = [...element.children].map((line, index) => {
		const labels = line.querySelectorAll('[data-ui="editor-label"]:not([data-hidden])');
		const words = [...labels].map((label) => label.textContent).join(' ');
		return [index + 1, words.replaceAll('\u00a0', ' ')];
	});
	return Object.fromEntries(said.filter(([, label]) => label));
}

/** The words that are underlined because hledger can't read them. */
export function underlinedIn(element: HTMLElement): string {
	return [...element.querySelectorAll('.ui-editor__wrong')]
		.map((part) => part.textContent)
		.join('');
}
