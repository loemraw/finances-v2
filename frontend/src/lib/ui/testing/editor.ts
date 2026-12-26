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

/** Types over all that is in an editor. */
export function typeOver(element: HTMLElement, text: string): void {
	element.focus();
	const view = viewOf(element);
	view.dispatch({
		changes: { from: 0, to: view.state.doc.length, insert: text },
		selection: { anchor: text.length },
		userEvent: 'input.type'
	});
}
