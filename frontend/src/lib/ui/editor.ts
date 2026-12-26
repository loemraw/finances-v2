/**
 * The editor in `TextEditor.svelte`, on CodeMirror. It's a module of its own because it's large, so
 * that a page loads it only once someone opens a text.
 *
 * CodeMirror puts its own styles in the page, outside of any layer, so ours can't override them.
 * What it does differently is switched off here. The rest of the look is in patterns.css.
 */
import {
	acceptCompletion,
	autocompletion,
	closeCompletion,
	completionStatus,
	pickedCompletion,
	startCompletion,
	type Completion,
	type CompletionSource
} from '@codemirror/autocomplete';
import {
	history,
	historyKeymap,
	insertNewlineKeepIndent,
	isolateHistory,
	redo,
	standardKeymap,
	undo
} from '@codemirror/commands';
import {
	EditorSelection,
	EditorState,
	Prec,
	StateEffect,
	StateField,
	type Extension,
	type Range,
	type Text
} from '@codemirror/state';
import {
	Decoration,
	EditorView,
	keymap,
	tooltips,
	WidgetType,
	type Command,
	type DecorationSet
} from '@codemirror/view';

/** A part of a line, from one character to another, and what class it gets. */
export interface Span {
	from: number;
	to: number;
	class: string;
	/** Shown in its place. It stays in the text, and the cursor passes it as one piece. */
	short?: string;
}

/** What is said at the end of a line. It isn't part of the text. */
export interface Label {
	/** From 1. */
	line: number;
	text: string;
	/** It also depends on other lines, so it may be wrong as soon as any of them changes. */
	dependsOnOthers: boolean;
}

export interface Suggestion {
	/** What it's called in the list. */
	name: string;
	/** What it puts in the text. */
	text: string;
	detail?: string;
	/** What comes after it at the end of a line. */
	gap?: string;
	onpick?: () => void;
}

/** What to choose from, in place of a part of the line. */
export interface Suggestions {
	from: number;
	to: number;
	options: Suggestion[];
}

/** Where someone is typing, or asks for the list. */
export interface TypingPlace {
	line: string;
	/** From 1. */
	number: number;
	at: number;
	isAsked: boolean;
}

export interface Edit {
	changes: { from: number; to?: number; insert?: string }[];
	/** Where the cursor goes, or what's chosen, in the text as it is then. */
	cursor?: 'end' | { from: number; to: number };
}

export interface EditorOptions {
	parent: HTMLElement;
	text: string;
	attributes: Record<string, string>;
	/** The parts of a line to show in their own way. */
	paint: (line: string, number: number) => Span[];
	suggest: (place: TypingPlace) => Suggestions | null;
	/** The list has closed. */
	onclosed: () => void;
	/** What a new line starts with after the first one. After others it's what they start with. */
	indent: string;
	onchange: (text: string) => void;
	/** Other labels can be seen, or the same ones elsewhere. */
	onlabels: (labels: Label[]) => void;
	onsubmit: () => void;
}

export interface Editor {
	/** Show another text, as if it had just been opened. */
	replace: (text: string) => void;
	/** Say something else at the ends of the lines. With null, what's there goes for now. */
	label: (labels: Label[] | null) => void;
	/** Underline a line, from 1. */
	mark: (line: number | null) => void;
	/** Change the text, so that one undo takes it back. */
	edit: (edit: Edit) => void;
	/** Open the list where the cursor is. */
	openList: () => void;
	focus: () => void;
	destroy: () => void;
}

const LOOK = EditorView.theme({
	'&.cm-focused': { outline: 'none' },
	'.cm-scroller': { fontFamily: 'inherit', lineHeight: 'inherit' },
	'.cm-content': { caretColor: 'var(--editor-caret)', padding: 'var(--editor-padding)' },
	'.cm-line': {
		// What doesn't fit goes on below, further in than any line starts.
		padding: '0 0 0 var(--editor-hang)',
		textIndent: 'calc(-1 * var(--editor-hang))'
	},
	'.cm-tooltip': {
		backgroundColor: 'var(--editor-list-bg)',
		border: 'var(--border-thin) solid var(--editor-border-color)',
		color: 'var(--editor-ink)'
	},
	'.cm-tooltip.cm-tooltip-autocomplete > ul': {
		fontFamily: 'var(--font-sans)',
		minWidth: '0',
		maxHeight: 'var(--editor-list-max-height)'
	},
	'.cm-tooltip.cm-tooltip-autocomplete > ul > li': {
		padding: 'var(--editor-option-padding)',
		lineHeight: 'var(--leading-tight)'
	},
	'.cm-tooltip-autocomplete ul li[aria-selected]': {
		background: 'var(--editor-option-active-bg)',
		color: 'var(--editor-option-active-ink)'
	},
	'.cm-completionDetail': { marginLeft: 'var(--space-2)', fontStyle: 'normal' }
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

	/** A click on it puts the cursor next to it. */
	override ignoreEvent(): boolean {
		return false;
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

/** Those that can be seen, with the lines they are on now. */
function seenLabels(state: EditorState): Label[] {
	const seen: Label[] = [];
	state.field(labels).between(0, state.doc.length, (position, _, { spec }) => {
		const { label, isOff } = spec.widget as LabelWidget;
		if (!isOff) {
			seen.push({ ...label, line: state.doc.lineAt(position).number });
		}
	});
	return seen;
}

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

/** Something shorter in place of a part of the text. */
class ShortWidget extends WidgetType {
	constructor(
		readonly short: string,
		readonly full: string,
		readonly className: string
	) {
		super();
	}

	override eq(other: ShortWidget): boolean {
		return other.short === this.short && other.full === this.full;
	}

	/** A click on it puts the cursor next to it. */
	override ignoreEvent(): boolean {
		return false;
	}

	override toDOM(): HTMLElement {
		const element = document.createElement('span');
		element.className = this.className;
		element.title = this.full;
		element.textContent = this.short;
		return element;
	}
}

interface Painted {
	all: DecorationSet;
	/** Those that are one piece. */
	short: DecorationSet;
}

function painted(paint: EditorOptions['paint']): Extension {
	const decorate = ({ doc }: EditorState): Painted => {
		const all: Range<Decoration>[] = [];
		const short: Range<Decoration>[] = [];
		for (let number = 1; number <= doc.lines; number += 1) {
			const { from, text } = doc.line(number);
			for (const span of paint(text, number)) {
				const [start, end] = [from + span.from, from + span.to];
				if (span.short === undefined) {
					all.push(Decoration.mark({ class: span.class }).range(start, end));
				} else {
					const widget = new ShortWidget(span.short, text.slice(span.from, span.to), span.class);
					short.push(Decoration.replace({ widget }).range(start, end));
				}
			}
		}
		return { all: Decoration.set([...all, ...short], true), short: Decoration.set(short) };
	};
	const field = StateField.define<Painted>({
		create: decorate,
		update: (shown, { docChanged, state }) => (docChanged ? decorate(state) : shown),
		provide: (own) => EditorView.decorations.from(own, ({ all }) => all)
	});
	return [
		field,
		EditorView.atomicRanges.of(({ state }) => state.field(field).short),
		// A double click would choose a word inside of such a piece.
		EditorState.transactionFilter.of((transaction) => {
			const { selection, docChanged, startState } = transaction;
			if (!selection || docChanged || selection.main.empty) {
				return transaction;
			}
			let { from, to } = selection.main;
			startState.field(field).short.between(from, to, (start, end) => {
				if (start < to && end > from) {
					[from, to] = [Math.min(from, start), Math.max(to, end)];
				}
			});
			if (from === selection.main.from && to === selection.main.to) {
				return transaction;
			}
			const isBackwards = selection.main.head < selection.main.anchor;
			const whole = isBackwards ? { anchor: to, head: from } : { anchor: from, head: to };
			return [transaction, { selection: whole }];
		})
	];
}

/** Put a suggestion in the text, with a gap after it unless there's one. */
function pick(view: EditorView, option: Completion, from: number, to: number, given: Suggestion) {
	const line = view.state.doc.lineAt(to);
	const after = line.text.slice(to - line.from);
	const isLast = after.trim() === '';
	const insert = `${given.text}${isLast ? (given.gap ?? after) : ''}`;
	const next = given.gap && !isLast ? after.length - after.trimStart().length : 0;
	given.onpick?.();
	view.dispatch({
		changes: { from, to: isLast ? line.to : to, insert },
		selection: { anchor: from + insert.length + next },
		annotations: [pickedCompletion.of(option), isolateHistory.of('full')],
		scrollIntoView: true,
		userEvent: 'input.complete'
	});
}

/** Where a list was opened that someone was asked to choose from. */
interface Asked {
	doc: Text;
	from: number;
	to: number;
}

/** Take back what was typed to search the list, so that one undo takes back the choice. */
function takeBackSearch(view: EditorView, asked: Asked): boolean {
	let count = 0;
	while (!view.state.doc.eq(asked.doc) && undo(view)) {
		count += 1;
	}
	if (view.state.doc.eq(asked.doc)) {
		return true;
	}
	for (; count > 0; count -= 1) {
		redo(view);
	}
	return false;
}

function suggesting(
	{ suggest, onclosed }: EditorOptions,
	list: { asked: Asked | null }
): Extension {
	const choose = (
		view: EditorView,
		option: Completion,
		from: number,
		to: number,
		given: Suggestion
	) => {
		const { asked } = list;
		if (asked && takeBackSearch(view, asked)) {
			pick(view, option, asked.from, asked.to, given);
		} else {
			pick(view, option, from, to, given);
		}
	};
	const source: CompletionSource = ({ state, pos, explicit }) => {
		const { from, text, number } = state.doc.lineAt(pos);
		const found = suggest({ line: text, number, at: pos - from, isAsked: explicit });
		return (
			found && {
				from: from + found.from,
				to: from + found.to,
				filter: false,
				options: found.options.map((given) => ({
					label: given.name,
					// Read out together with the name, so there's a space between them.
					detail: given.detail && ` ${given.detail}`,
					apply: (view, option, start, end) => choose(view, option, start, end, given)
				}))
			}
		);
	};
	/** Take what's chosen, or the first one for someone who is faster than the list. */
	const accept: Command = (view) => {
		if (acceptCompletion(view)) {
			return true;
		}
		const { state } = view;
		const { from, text, number } = state.doc.lineAt(state.selection.main.head);
		const place = { line: text, number, at: state.selection.main.head - from, isAsked: false };
		const found = completionStatus(state) === 'pending' ? suggest(place) : null;
		const [first] = found?.options ?? [];
		if (!found || !first) {
			// Otherwise Tab may go into the list, which scrolls, and the list may go away under it.
			closeCompletion(view);
			return false;
		}
		const option = { label: first.name };
		choose(view, option, from + found.from, from + found.to, first);
		return true;
	};
	return [
		autocompletion({
			override: [source],
			icons: false,
			// It's all there already, so someone who types fast gets what they see.
			activateOnTypingDelay: 0,
			interactionDelay: 0
		}),
		EditorState.phrases.of({ Completions: 'Suggestions' }),
		// Without an open list, Tab leaves the editor as it leaves any other field.
		Prec.highest(
			keymap.of([
				{ key: 'Enter', run: accept },
				{ key: 'Tab', run: accept }
			])
		),
		tooltips({ tooltipSpace: seenPart }),
		EditorView.updateListener.of(({ state, startState }) => {
			if (completionStatus(startState) !== null && completionStatus(state) === null) {
				list.asked = null;
				onclosed();
			}
		})
	];
}

/** The part of the page that's seen. On a phone, that's what the keyboard leaves. */
function seenPart({ dom }: EditorView) {
	const { clientWidth, clientHeight } = dom.ownerDocument.documentElement;
	const { offsetTop = 0, offsetLeft = 0, width, height } = window.visualViewport ?? {};
	return {
		top: offsetTop,
		left: offsetLeft,
		right: offsetLeft + (width ?? clientWidth),
		bottom: offsetTop + (height ?? clientHeight)
	};
}

export function createEditor(options: EditorOptions): Editor {
	const { parent, attributes, paint, indent, onchange, onlabels, onsubmit } = options;

	const list: { asked: Asked | null } = { asked: null };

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
				EditorView.lineWrapping,
				EditorView.contentAttributes.of(attributes),
				history(),
				suggesting(options, list),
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
				EditorView.updateListener.of(({ docChanged, state, startState }) => {
					if (docChanged) {
						onchange(state.doc.toString());
					}
					if (state.field(labels) !== startState.field(labels)) {
						onlabels(seenLabels(state));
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
		edit: ({ changes, cursor }) => {
			const change = view.state.changes(changes);
			const { from, to } =
				cursor === 'end' ? { from: change.newLength, to: change.newLength } : (cursor ?? {});
			view.dispatch({
				changes: change,
				// Typing after this starts at the left of what's chosen, so nothing of it is searched for.
				selection: from === undefined ? undefined : EditorSelection.single(to ?? from, from),
				annotations: isolateHistory.of('full'),
				scrollIntoView: from !== undefined,
				userEvent: 'input'
			});
		},
		openList: () => {
			const { from, to } = view.state.selection.main;
			list.asked = { doc: view.state.doc, from, to };
			startCompletion(view);
		},
		focus: () => view.focus(),
		destroy: () => view.destroy()
	};
}
