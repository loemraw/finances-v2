/**
 * The editor in `TextEditor.svelte`, on CodeMirror. It's a module of its own because it's large, so
 * that a page loads it only once someone opens a text.
 *
 * CodeMirror puts its own styles in the page, outside of any layer, so ours can't override them.
 * What it does differently is switched off here. The rest of the look is in patterns.css.
 */
import {
	history,
	historyKeymap,
	insertNewlineKeepIndent,
	standardKeymap
} from '@codemirror/commands';
import {
	EditorState,
	RangeSetBuilder,
	StateEffect,
	StateField,
	type Extension,
	type Range
} from '@codemirror/state';
import {
	Decoration,
	EditorView,
	keymap,
	ViewPlugin,
	WidgetType,
	type Command,
	type DecorationSet,
	type ViewUpdate
} from '@codemirror/view';

/** A part of a line, from one character to another, and what class it gets. */
export interface Span {
	from: number;
	to: number;
	class: string;
}

/** What is said at the end of a line. It isn't part of the text. */
export interface Label {
	/** From 1. */
	line: number;
	text: string;
	/** It also depends on other lines, so it may be wrong as soon as any of them changes. */
	dependsOnOthers: boolean;
}

export interface EditorOptions {
	parent: HTMLElement;
	text: string;
	attributes: Record<string, string>;
	/** The parts of a line to show in their own way. */
	paint: (line: string, number: number) => Span[];
	/** What a new line starts with after the first one. After others it's what they start with. */
	indent: string;
	onchange: (text: string) => void;
	onsubmit: () => void;
}

export interface Editor {
	/** Show another text, as if it had just been opened. */
	replace: (text: string) => void;
	/** Say something else at the ends of the lines. With null, what's there goes for now. */
	label: (labels: Label[] | null) => void;
	/** Underline a line, from 1. */
	mark: (line: number | null) => void;
	destroy: () => void;
}

const LOOK = EditorView.theme({
	'&.cm-focused': { outline: 'none' },
	'.cm-scroller': { fontFamily: 'inherit', lineHeight: 'inherit' },
	'.cm-content': { caretColor: 'var(--editor-caret)', padding: 'var(--editor-padding)' },
	'.cm-line': { padding: '0' }
});

const setLabels = StateEffect.define<Label[] | null>();
const setMark = StateEffect.define<number | null>();

class LabelWidget extends WidgetType {
	constructor(
		readonly label: Label,
		/** It keeps its place, so that nothing moves until there's another one. */
		readonly isOff: boolean
	) {
		super();
	}

	override eq(other: LabelWidget): boolean {
		return other.label.text === this.label.text && other.isOff === this.isOff;
	}

	override toDOM(): HTMLElement {
		const element = document.createElement('span');
		element.className = 'ui-editor__label';
		element.dataset.ui = 'editor-label';
		// Screen readers get all of them as the description of the field.
		element.setAttribute('aria-hidden', 'true');
		if (this.isOff) {
			element.dataset.hidden = 'true';
		}
		element.textContent = this.label.text;
		return element;
	}
}

const labelAt = (label: Label, isOff: boolean, at: number): Range<Decoration> =>
	Decoration.widget({ widget: new LabelWidget(label, isOff), side: 1 }).range(at);

/** The labels. One that may be wrong since the text has changed is hidden until it's set again. */
const labels = StateField.define<DecorationSet>({
	create: () => Decoration.none,
	update(shown, transaction) {
		const { state, startState, changes, docChanged } = transaction;
		const given = transaction.effects.find((effect) => effect.is(setLabels));
		if (given?.value) {
			const known = given.value.filter(({ line }) => line <= state.doc.lines);
			return Decoration.set(
				known.map((label) => labelAt(label, false, state.doc.line(label.line).to)),
				true
			);
		}
		if (!docChanged && !given) {
			return shown;
		}
		const kept = new Map<number, Range<Decoration>>();
		shown.between(0, startState.doc.length, (position, _, { spec }) => {
			const { label, isOff } = spec.widget as LabelWidget;
			const line = startState.doc.lineAt(position);
			const isWrong =
				Boolean(given) ||
				(docChanged && label.dependsOnOthers) ||
				Boolean(changes.touchesRange(line.from, line.to));
			const { to } = state.doc.lineAt(changes.mapPos(line.from, 1));
			// Two lines may have become one.
			if (!kept.has(to)) {
				kept.set(to, labelAt(label, isOff || isWrong, to));
			}
		});
		return Decoration.set([...kept.values()], true);
	},
	provide: (field) => EditorView.decorations.from(field)
});

const MARKED = Decoration.mark({ class: 'ui-editor__wrong' });

const marked = StateField.define<DecorationSet>({
	create: () => Decoration.none,
	update(shown, { state, effects, docChanged }) {
		const given = effects.find((effect) => effect.is(setMark));
		if (!given) {
			// It was about the text before.
			return docChanged ? Decoration.none : shown;
		}
		if (given.value === null || given.value > state.doc.lines) {
			return Decoration.none;
		}
		const { from, to, text } = state.doc.line(given.value);
		const start = from + text.length - text.trimStart().length;
		return start < to ? Decoration.set(MARKED.range(start, to)) : Decoration.none;
	},
	provide: (field) => EditorView.decorations.from(field)
});

function painted(paint: EditorOptions['paint']): Extension {
	const decorate = ({ state }: EditorView): DecorationSet => {
		const builder = new RangeSetBuilder<Decoration>();
		for (let number = 1; number <= state.doc.lines; number += 1) {
			const { from, text } = state.doc.line(number);
			for (const span of paint(text, number)) {
				if (span.from < span.to) {
					const decoration = Decoration.mark({ class: span.class });
					builder.add(from + span.from, from + span.to, decoration);
				}
			}
		}
		return builder.finish();
	};
	return ViewPlugin.fromClass(
		class {
			decorations: DecorationSet;

			constructor(view: EditorView) {
				this.decorations = decorate(view);
			}

			update({ docChanged, view }: ViewUpdate) {
				if (docChanged) {
					this.decorations = decorate(view);
				}
			}
		},
		{ decorations: (plugin) => plugin.decorations }
	);
}

export function createEditor(options: EditorOptions): Editor {
	const { parent, attributes, paint, indent, onchange, onsubmit } = options;

	const startLine: Command = (view) => {
		const { state } = view;
		const { from, empty } = state.selection.main;
		const first = state.doc.line(1);
		if (!empty || from > first.to || first.text.trim() === '') {
			return insertNewlineKeepIndent(view);
		}
		view.dispatch(state.replaceSelection(`\n${indent}`), {
			scrollIntoView: true,
			userEvent: 'input'
		});
		return true;
	};
	const submit: Command = () => {
		onsubmit();
		return true;
	};

	const createState = (text: string) =>
		EditorState.create({
			doc: text,
			extensions: [
				LOOK,
				EditorView.contentAttributes.of(attributes),
				history(),
				// Tab isn't among these, so it leaves the editor as it leaves any other field.
				keymap.of([
					{ key: 'Ctrl-Enter', run: submit },
					{ key: 'Cmd-Enter', run: submit },
					{ key: 'Enter', run: startLine },
					...historyKeymap,
					...standardKeymap
				]),
				painted(paint),
				labels,
				marked,
				EditorView.updateListener.of(({ docChanged, state }) => {
					if (docChanged) {
						onchange(state.doc.toString());
					}
				})
			]
		});

	const view = new EditorView({ parent, state: createState(options.text) });
	return {
		// Undoing doesn't go back to the text before, so nobody ends up saving that one.
		replace: (text) => view.setState(createState(text)),
		label: (given) => view.dispatch({ effects: setLabels.of(given) }),
		mark: (line) => view.dispatch({ effects: setMark.of(line) }),
		destroy: () => view.destroy()
	};
}
