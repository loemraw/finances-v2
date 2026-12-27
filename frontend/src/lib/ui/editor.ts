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
	currentCompletions,
	pickedCompletion,
	setSelectedCompletion,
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
	ChangeSet,
	EditorSelection,
	EditorState,
	Prec,
	StateEffect,
	StateField,
	type ChangeDesc,
	type ChangeSpec,
	type Extension,
	type Range,
	type Text,
	type Transaction,
	type TransactionSpec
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
}

/** A part of the text that isn't shown. It can go over a line break. */
export interface HiddenPart {
	from: number;
	to: number;
	/** Nothing comes after it in its line. */
	isLast: boolean;
}

export interface Hidden {
	/** Where it is in a text. */
	find: (text: string) => HiddenPart | null;
	/** What it's written like at the end of a line. */
	attach: (line: string) => string;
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
	/** Which of them Enter takes. With null, nothing is taken until someone moves into the list. */
	marked: number | null;
}

/** Where someone is typing, or asks for the list. */
export interface TypingPlace {
	line: string;
	/** From 1. */
	number: number;
	at: number;
	isAsked: boolean;
	/** What's chosen, if there is something and it's all in this line. */
	chosen: { from: number; to: number } | null;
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
	hidden: Hidden;
	/** All of what is at a place in a line, for someone who double-clicks on it. */
	wholeAt: (line: string, number: number, at: number) => { from: number; to: number } | null;
	/** Whether the list opens when just this is chosen. */
	isListed: (line: string, number: number, chosen: { from: number; to: number }) => boolean;
	suggest: (place: TypingPlace) => Suggestions | null;
	/** The list has closed. */
	onclosed: () => void;
	/** The line that the cursor is on, from 1, or null if it isn't in the text. */
	oncursor: (line: number | null) => void;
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

function painted(paint: EditorOptions['paint']): Extension {
	const decorate = ({ doc }: EditorState): DecorationSet => {
		const all: Range<Decoration>[] = [];
		for (let number = 1; number <= doc.lines; number += 1) {
			const { from, text } = doc.line(number);
			for (const span of paint(text, number)) {
				all.push(Decoration.mark({ class: span.class }).range(from + span.from, from + span.to));
			}
		}
		return Decoration.set(all, true);
	};
	return StateField.define<DecorationSet>({
		create: decorate,
		update: (shown, { docChanged, state }) => (docChanged ? decorate(state) : shown),
		provide: (own) => EditorView.decorations.from(own)
	});
}

/**
 * A double click chooses all of what it's on. A triple click chooses a line without the break after
 * it, so that typing over it doesn't take the next line along.
 */
function choosingWhole(wholeAt: EditorOptions['wholeAt']): Extension {
	return [
		EditorView.domEventHandlers({
			dblclick: (_, view) => {
				const { from, to, empty } = view.state.selection.main;
				const line = view.state.doc.lineAt(from);
				const whole = wholeAt(line.text, line.number, from - line.from);
				if (!empty && whole && to <= line.from + whole.to) {
					view.dispatch({
						selection: { anchor: line.from + whole.from, head: line.from + whole.to },
						userEvent: 'select'
					});
				}
			}
		}),
		EditorState.transactionFilter.of((transaction) => {
			const { newDoc: doc, selection } = transaction;
			if (!selection || !transaction.isUserEvent('select.pointer')) {
				return transaction;
			}
			const { from, to, anchor, head } = selection.main;
			if (from === to || doc.lineAt(from).from !== from || doc.lineAt(to).from !== to) {
				return transaction;
			}
			const chosen = head < anchor ? { anchor: to - 1, head } : { anchor, head: to - 1 };
			return [transaction, { selection: chosen }];
		})
	];
}

/** Where the part is that isn't shown, and the text that it is. */
interface HiddenPlace extends HiddenPart {
	text: string;
}

const setHidden = StateEffect.define<HiddenPlace>();

const placeOf = (doc: Text, part: HiddenPart | null): HiddenPlace | null =>
	part && { ...part, text: doc.sliceString(part.from, part.to) };

/** Where the cursor is when it's at the part, so that nothing is typed on its other side. */
const besideOf = ({ from, to, isLast }: HiddenPart) => (isLast ? from : to);

/**
 * A part of the text that's kept, but can't be seen or typed into. It stays at the end of the line
 * that it's about, whatever is typed there.
 */
function hiding({ find, attach }: Hidden): Extension {
	const field = StateField.define<HiddenPlace | null>({
		create: ({ doc }) => placeOf(doc, find(doc.toString())),
		update(hidden, { state, changes, effects, docChanged }) {
			const given = effects.find((effect) => effect.is(setHidden));
			if (given) {
				return given.value;
			}
			if (!docChanged) {
				return hidden;
			}
			return move(hidden, changes, state.doc) ?? placeOf(state.doc, find(state.doc.toString()));
		},
		provide: (own) => [
			EditorView.decorations.from(own, (hidden) => decorate(hidden)),
			EditorView.atomicRanges.of(({ state }) => decorate(state.field(own)))
		]
	});
	const decorate = (hidden: HiddenPlace | null): DecorationSet =>
		hidden && hidden.from < hidden.to
			? Decoration.set(Decoration.replace({}).range(hidden.from, hidden.to))
			: Decoration.none;

	/** Where it is after a change, or null if it isn't all there any more. */
	function move(hidden: HiddenPlace | null, changes: ChangeDesc, doc: Text): HiddenPlace | null {
		if (!hidden) {
			return null;
		}
		const [from, to] = [changes.mapPos(hidden.from, 1), changes.mapPos(hidden.to, -1)];
		return from < to && doc.sliceString(from, to) === hidden.text ? { ...hidden, from, to } : null;
	}

	/** Deleting what can't be seen deletes what's next to it. */
	function deleteBeside(hidden: HiddenPlace, transaction: Transaction): TransactionSpec | null {
		const { startState, changes } = transaction;
		let isAll = false;
		changes.iterChanges((from, to, _from, _to, insert) => {
			isAll = from === hidden.from && to === hidden.to && insert.length === 0;
		});
		if (!isAll || !transaction.isUserEvent('delete')) {
			return null;
		}
		const at = hidden.isLast ? hidden.to : hidden.from - 1;
		return at >= 0 && at < startState.doc.length
			? { changes: { from: at, to: at + 1 }, userEvent: 'delete' }
			: {};
	}

	/** Put it back at the end of its line, if a change took it away or put something behind it. */
	function putBack(
		hidden: HiddenPlace,
		{ startState, changes, newDoc }: Transaction
	): { changes: ChangeSpec; place: HiddenPlace } | null {
		const start = startState.doc.lineAt(hidden.from).from;
		const line = newDoc.lineAt(changes.mapPos(start, 1));
		const moved = move(hidden, changes, newDoc);
		const isThere =
			moved &&
			(!moved.isLast || (moved.from <= line.to && newDoc.lineAt(moved.to).to === moved.to));
		const end = startState.doc.lineAt(start).to;
		// Someone who replaces the whole line, or everything, may have brought another one.
		let isReplaced = false;
		changes.iterChanges((from, to, _from, _to, insert) => {
			const isAround = from <= hidden.from && to >= hidden.to;
			const isWhole = from <= start && (to > end || to === startState.doc.length);
			isReplaced ||= isAround && (isWhole || find(insert.toString()) !== null);
		});
		if (isThere || isReplaced) {
			return null;
		}
		// It may have the end of its line in it. What comes after it is then in the same line.
		const inLine = moved && moved.from <= line.to ? moved : null;
		const lineEnd = inLine ? newDoc.lineAt(inLine.to).to : line.to;
		const rest = inLine
			? newDoc.sliceString(line.from, inLine.from) + newDoc.sliceString(inLine.to, lineEnd)
			: line.text;
		const text = attach(rest);
		// What's taken away before it moves it.
		const from = lineEnd - (inLine ? inLine.to - inLine.from : 0);
		return {
			changes: [
				...(moved ? [{ from: moved.from, to: moved.to }] : []),
				{ from: lineEnd, insert: text }
			],
			place: { from, to: from + text.length, text, isLast: true }
		};
	}

	const keepWhole = EditorState.transactionFilter.of((transaction) => {
		const hidden = transaction.startState.field(field);
		if (!hidden || !(transaction.docChanged || transaction.selection)) {
			return transaction;
		}
		const instead = transaction.docChanged ? deleteBeside(hidden, transaction) : null;
		if (instead) {
			// Comes by here again, for what this does to it.
			return transaction.startState.update(instead);
		}
		const back = transaction.docChanged ? putBack(hidden, transaction) : null;
		const place =
			back?.place ??
			(transaction.docChanged ? move(hidden, transaction.changes, transaction.newDoc) : hidden);
		if (!place) {
			return transaction;
		}
		const fix = back && ChangeSet.of(back.changes, transaction.newDoc.length);
		const mapped = fix ? transaction.newSelection.map(fix) : transaction.newSelection;
		const selection = EditorSelection.create(
			mapped.ranges.map(({ anchor, head }) => {
				const [start, end] = [anchor, head].map((at) =>
					at >= place.from && at <= place.to ? besideOf(place) : at
				);
				return EditorSelection.range(start ?? anchor, end ?? head);
			}),
			mapped.mainIndex
		);
		if (!fix && selection.eq(transaction.newSelection)) {
			return transaction;
		}
		return [
			transaction,
			{
				...(fix ? { changes: fix, effects: setHidden.of(place) } : {}),
				selection,
				sequential: true
			}
		];
	});

	/** The cursor goes on past it, which it wouldn't by itself. */
	const pass =
		(isForward: boolean, extend: boolean): Command =>
		(view) => {
			const { state } = view;
			const hidden = state.field(field);
			const { anchor, head, empty } = state.selection.main;
			if (!hidden || hidden.isLast !== isForward || head !== besideOf(hidden)) {
				return false;
			}
			const next = isForward ? hidden.to + 1 : hidden.from - 1;
			if (next < 0 || next > state.doc.length || (!empty && !extend)) {
				return false;
			}
			view.dispatch({
				selection: { anchor: extend ? anchor : next, head: next },
				scrollIntoView: true,
				userEvent: 'select'
			});
			return true;
		};
	const arrows = ['', 'Ctrl-', 'Alt-'].flatMap((held) => [
		{ key: `${held}ArrowRight`, run: pass(true, false), shift: pass(true, true) },
		{ key: `${held}ArrowLeft`, run: pass(false, false), shift: pass(false, true) }
	]);

	return [
		field,
		keepWhole,
		Prec.high(keymap.of(arrows)),
		EditorView.clipboardOutputFilter.of((text, state) => {
			const hidden = state.field(field);
			return hidden ? text.replace(hidden.text, '') : text;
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

/** An option in CodeMirror's list, and whether it's the one to mark when that opens. */
interface Option extends Completion {
	isMarked: boolean;
}

function suggesting(
	{ suggest, isListed, onclosed }: EditorOptions,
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
	const placeAt = (state: EditorState, isAsked: boolean): TypingPlace => {
		const { from: start, to: end, head, empty } = state.selection.main;
		const { from, to, text, number } = state.doc.lineAt(head);
		const isInLine = !empty && start >= from && end <= to;
		const chosen = isInLine ? { from: start - from, to: end - from } : null;
		return { line: text, number, at: head - from, isAsked, chosen };
	};
	const source: CompletionSource = ({ state, pos, explicit }) => {
		const { from } = state.doc.lineAt(pos);
		const found = suggest(placeAt(state, explicit));
		return (
			found && {
				from: from + found.from,
				to: from + found.to,
				filter: false,
				options: found.options.map((given, index): Option => ({
					isMarked: index === found.marked,
					label: given.name,
					// Read out together with the name, so there's a space between them.
					detail: given.detail && ` ${given.detail}`,
					apply: (view, option, start, end) => choose(view, option, start, end, given)
				}))
			}
		);
	};
	/** Take what's marked, also for someone who is faster than the list. */
	const accept = (view: EditorView): 'taken' | 'closed' | 'nothing' => {
		if (acceptCompletion(view)) {
			return 'taken';
		}
		const { state } = view;
		const status = completionStatus(state);
		const found = status === 'pending' ? suggest(placeAt(state, false)) : null;
		const marked = found?.options[found.marked ?? -1];
		if (!found || !marked) {
			// Otherwise Tab may go into the list, which scrolls, and the list may go away under it.
			closeCompletion(view);
			return status === 'active' || found ? 'closed' : 'nothing';
		}
		const { from } = state.doc.lineAt(state.selection.main.head);
		choose(view, { label: marked.name }, from + found.from, from + found.to, marked);
		return 'taken';
	};
	return [
		autocompletion({
			override: [source],
			icons: false,
			// It's all there already, so someone who types fast gets what they see.
			activateOnTypingDelay: 0,
			interactionDelay: 0,
			// It depends on what's suggested whether one of them is marked, and which.
			selectOnOpen: false
		}),
		EditorState.phrases.of({ Completions: 'Suggestions' }),
		// Without an open list, Tab leaves the editor as it leaves any other field.
		Prec.highest(
			keymap.of([
				// What was typed stays, and Enter only closes the list if nothing in it is marked.
				{ key: 'Enter', run: (view) => accept(view) !== 'nothing' },
				{ key: 'Tab', run: (view) => accept(view) === 'taken' }
			])
		),
		tooltips({ tooltipSpace: seenPart }),
		EditorView.updateListener.of(({ view, state, startState, docChanged, selectionSet }) => {
			const options = currentCompletions(state);
			if (options !== currentCompletions(startState)) {
				const marked = options.findIndex((option) => (option as Option).isMarked);
				if (marked >= 0) {
					view.dispatch({ effects: setSelectedCompletion(marked) });
				}
			}
			if (completionStatus(startState) !== null && completionStatus(state) === null) {
				list.asked = null;
				onclosed();
			}
			const { line, number, chosen } = placeAt(state, false);
			if (selectionSet && !docChanged && chosen && isListed(line, number, chosen)) {
				startCompletion(view);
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
	const { parent, attributes, paint, indent, onchange, onlabels, oncursor, onsubmit } = options;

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
				// The one given last goes first.
				hiding(options.hidden),
				choosingWhole(options.wholeAt),
				labels,
				marked,
				EditorView.updateListener.of(({ view, docChanged, state, startState }) => {
					oncursor(view.hasFocus ? state.doc.lineAt(state.selection.main.head).number : null);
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
