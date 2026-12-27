<script lang="ts">
	import { onDestroy, onMount, untrack } from 'svelte';
	import { reasonFor } from '$lib/api/client';
	import { Button, Reason, TextEditor, type Label, type TypingPlace } from '$lib/ui';
	import { lastWords, loadWords, readUnsaved, type Names, type Reading } from '../data';
	import { actionsFor, type Action } from './actions';
	import { labelsFor } from './labels';
	import { hideId } from './hidden';
	import { accountsIn, assetsIn, insideOf, isCategory, readLine, wholeAt } from './lines';
	import { paintLine } from './paint';
	import { suggestFor, type Wanted } from './suggest';

	interface Props {
		/** The transaction that the text is for. */
		id: string;
		text: string;
		/** The categories to add with it, which may not be in the text any more. */
		added: string[];
		names: Names;
		/** Something else says already what's wrong. */
		quiet: boolean;
		/** It can't be saved any more, so there's nothing to change. The text can still be copied. */
		isOver: boolean;
		/** A category in the text that isn't in the books, and that nobody has asked to add. */
		missing: string | null;
		/** Before "It's a move" does something. If it gives true, something else goes on with that. */
		onmove: () => Promise<boolean>;
		onsubmit: () => void;
	}

	let {
		id,
		text = $bindable(),
		added = $bindable(),
		names,
		quiet,
		isOver,
		missing = $bindable(),
		onmove,
		onsubmit
	}: Props = $props();

	/** How long after the last key hledger is asked, and how long after that it may complain. */
	const READ_AFTER = 300;
	const COMPLAIN_AFTER = 1000;

	/** What hledger can't read, once the person has paused. */
	let problem = $state.raw<Reading['problem']>(null);
	/** The last text that hledger could read. */
	let read = $state.raw<{ text: string; reading: Reading } | null>(null);
	/** Why there was no answer about the text. */
	let unanswered = $state<string | null>(null);
	/** Nobody has typed for a moment, so it may be said what's missing. */
	let isPaused = $state(false);
	/** The list is open, with something that fits what's typed. */
	let isChoosing = $state(false);
	let cursorLine = $state<number | null>(null);
	/** A button that was pressed before hledger had answered. */
	let waiting: Action['id'] | null = null;
	/** What the last button wants to be suggested, until the list closes. */
	let wanted: Wanted | null = null;
	/** The line that "Add a split" made, for as long as the cursor stays there. */
	let splitLine: number | null = null;
	let words = $state.raw(lastWords());
	let editor: TextEditor | undefined = $state();
	let frame: HTMLElement | undefined = $state();
	let asking: AbortController | undefined;
	let timers: ReturnType<typeof setTimeout>[] = [];

	const labels = $derived.by<Label[] | null>(() => {
		if (unanswered) {
			return [];
		}
		return read?.text === text ? labelsFor(read.reading, names, added) : null;
	});
	const actions = $derived(read ? actionsFor(read.text, read.reading, names) : []);
	const lines = $derived(text.split('\n'));
	/** Someone is about to type on an empty line in between. */
	const isMidway = $derived(
		cursorLine !== null &&
			lines[cursorLine - 1]?.trim() === '' &&
			lines.slice(cursorLine).some((line) => line.trim() !== '')
	);
	const hidden = $derived(hideId(id));

	$effect(() => {
		if (problem && !isMidway) {
			// Nothing should look like an empty line when someone looks for what's wrong.
			editor?.closeGaps();
		}
	});

	$effect(() => {
		const parts = read?.text === text ? read.reading.parts : [];
		missing =
			parts.find(
				({ account, is_new: isNew }) => isNew && isCategory(account) && !added.includes(account)
			)?.account ?? null;
	});

	function stop() {
		asking?.abort();
		asking = undefined;
		timers.forEach(clearTimeout);
		timers = [];
	}

	/** Say something about the text, once nobody has typed for a moment. */
	function afterPause(typedAt: number, say: () => void) {
		timers.push(setTimeout(say, typedAt + COMPLAIN_AFTER - performance.now()));
	}

	async function ask(typed: string, typedAt: number) {
		asking = new AbortController();
		const { signal } = asking;
		let answer: Reading;
		try {
			answer = await readUnsaved(id, typed, signal);
		} catch (err) {
			// The text can still be saved, only without knowing what hledger makes of it.
			if (!signal.aborted) {
				asking = undefined;
				waiting = null;
				afterPause(typedAt, () => (unanswered = reasonFor(err)));
			}
			return;
		}
		if (signal.aborted) {
			return;
		}
		if (answer.problem) {
			waiting = null;
			afterPause(typedAt, () => (problem = answer.problem));
			return;
		}
		read = { text: typed, reading: answer };
		afterPause(typedAt, () => (isPaused = true));
		if (waiting && isStillHere()) {
			press(waiting);
		}
		waiting = null;
	}

	let isFirst = true;
	$effect(() => {
		const typed = text;
		untrack(() => {
			stop();
			problem = null;
			unanswered = null;
			isPaused = false;
			waiting = null;
			// What was opened is complete, so nobody has to wait.
			const [typedAt, delay] = isFirst ? [-Infinity, 0] : [performance.now(), READ_AFTER];
			isFirst = false;
			timers.push(setTimeout(() => void ask(typed, typedAt), delay));
		});
	});

	/** Whoever has gone on to something else isn't brought back. */
	function isStillHere(): boolean {
		const { activeElement, body } = document;
		return activeElement === body || (frame?.contains(activeElement) ?? false);
	}

	/** Do what a button says, once it's known what the lines are. */
	function press(pressed: Action['id']) {
		waiting = null;
		if (read?.text !== text) {
			waiting = pressed;
			if (!asking) {
				stop();
				void ask(text, performance.now());
			}
			return;
		}
		if (pressed === 'move') {
			void move();
		} else {
			change(pressed);
		}
	}

	async function move() {
		if (!(await onmove()) && isStillHere()) {
			change('move');
		}
	}

	function change(pressed: Action['id']) {
		if (read?.text !== text) {
			return;
		}
		const action = actionsFor(text, read.reading, names).find((one) => one.id === pressed);
		if (action && editor) {
			// It's the last one, whatever else changes.
			splitLine = action.id === 'split' ? text.trimEnd().split('\n').length + 1 : null;
			void editor.edit(action.edit);
			if (action.wanted) {
				wanted = action.wanted;
				editor.openList();
			}
		}
	}

	/** Ask again, after there was no answer. */
	function retry() {
		stop();
		unanswered = null;
		editor?.focus();
		void ask(text, -Infinity);
	}

	function suggest(place: TypingPlace) {
		const found = suggestFor(
			{ ...place, wanted, isSplit: place.number === splitLine },
			{
				names,
				words,
				present: accountsIn(text),
				used: assetsIn(text),
				onnew: add
			}
		);
		isChoosing = found !== null && found.marked !== null;
		return found;
	}

	/** Have a category added to the books, together with the text. */
	function add(category: string) {
		added = [...new Set([...added, category])];
	}

	/** Whether someone has chosen all of an account, to see what else there is. */
	function isListed(line: string, number: number, chosen: { from: number; to: number }): boolean {
		const { account } = readLine(line, number);
		const inside = account && insideOf(account);
		return inside?.from === chosen.from && inside.to === chosen.to;
	}

	export function addMissing(): void {
		if (missing) {
			add(missing);
			editor?.focus();
		}
	}

	/** Suggest other own accounts in place of the category. */
	export function chooseAccount(): void {
		change('move');
	}

	/** The button that starts a move, or else the text. */
	export function focusMove(): void {
		(frame?.querySelector<HTMLElement>('[data-action="move"]') ?? editor)?.focus();
	}

	export function focus(): void {
		editor?.focus();
	}

	onMount(() => {
		void loadWords().then((loaded) => (words = loaded));
	});

	onDestroy(stop);
</script>

<div class="ui-stack ui-stack--sm" bind:this={frame}>
	<TextEditor
		label="hledger text"
		bind:value={text}
		{labels}
		wrongLine={isMidway ? null : (problem?.line ?? null)}
		paint={paintLine}
		{hidden}
		{wholeAt}
		{isListed}
		indent="    "
		{suggest}
		onclosed={() => {
			wanted = null;
			isChoosing = false;
		}}
		oncursor={(line) => {
			cursorLine = line;
			if (line !== null && line !== splitLine) {
				splitLine = null;
			}
		}}
		{onsubmit}
		bind:this={editor}
	/>
	{#if actions.length > 0}
		<div class="ui-editor__actions" role="group" aria-label="Change the text">
			{#each actions as action (action.id)}
				<Button
					data-action={action.id}
					disabled={isOver || problem !== null || unanswered !== null}
					onclick={() => press(action.id)}
				>
					{action.name}
				</Button>
			{/each}
		</div>
	{/if}
	<div role="status">
		{#if unanswered}
			<div class="ui-editor__problem" data-ui="editor-problem">
				<Reason reason={unanswered} />
				<p>Labels and buttons are off until then. What you typed is still here.</p>
				<div><Button onclick={retry}>Try again</Button></div>
			</div>
		{:else if problem && !quiet && !isMidway}
			<div class="ui-editor__problem" data-ui="editor-problem">
				<Reason reason={problem.message} />
			</div>
		{:else if missing && isPaused && !isChoosing && !quiet}
			<div class="ui-editor__problem" data-ui="editor-problem">
				<p>Your books have no category called {missing} yet.</p>
				<div><Button onclick={addMissing}>Add it as a new category</Button></div>
			</div>
		{/if}
	</div>
</div>
