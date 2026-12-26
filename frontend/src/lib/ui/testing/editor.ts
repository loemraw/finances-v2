/** How tests read and type in `TextEditor`, whose text isn't the value of an ordinary field. */

import { EditorView } from '@codemirror/view';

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
	viewOf(element).dispatch({
		changes: { from, to, insert: text },
		selection: { anchor: from + text.length },
		userEvent: how
	});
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
	const [before = '', ...after] = textIn(element).split(words);
	if (after.length !== 1) throw new Error(`"${words}" isn't in the text once`);
	typeInstead(element, before.length, before.length + words.length, others);
}

/** What is said at the ends of the lines, by their number from 1, without what is hidden. */
export function labelsIn(element: HTMLElement): Record<number, string> {
	const said = [...element.children].map((line, index) => {
		const labels = line.querySelectorAll('[data-ui="editor-label"]:not([data-hidden])');
		return [index + 1, [...labels].map((label) => label.textContent).join(' ')];
	});
	return Object.fromEntries(said.filter(([, label]) => label));
}

/** The words that are underlined because hledger can't read them. */
export function underlinedIn(element: HTMLElement): string {
	return [...element.querySelectorAll('.ui-editor__wrong')]
		.map((part) => part.textContent)
		.join('');
}
