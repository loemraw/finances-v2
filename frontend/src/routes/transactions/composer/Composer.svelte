<script lang="ts">
	import { onDestroy, onMount, untrack } from 'svelte';
	import { Button, Reason, TextEditor, type Label, type TypingPlace } from '$lib/ui';
	import { lastWords, loadWords, readUnsaved, type Names, type Reading } from '../data';
	import { actionsFor, type Action } from './actions';
	import { labelsFor } from './labels';
	import { accountsIn } from './lines';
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
		onmove,
		onsubmit
	}: Props = $props();

	/** How long after the last key hledger is asked, and how long after that it may complain. */
	const READ_AFTER = 300;
	const COMPLAIN_AFTER = 1000;

	/** hledger's last answer. It may be about an earlier text. */
	let reading = $state.raw<Reading | null>(null);
	/** What hledger can't read, once the person has paused. */
	let problem = $state.raw<Reading['problem']>(null);
	/** The last text that hledger could read, for the buttons. */
	let read = $state.raw<{ text: string; reading: Reading } | null>(null);
	/** There was no answer about the text. */
	let isUnanswered = $state(false);
	/** A button that was pressed before hledger had answered. */
	let waiting: Action['id'] | null = null;
	/** What the last button wants to be suggested, until the list closes. */
	let wanted: Wanted | null = null;
	let words = $state.raw(lastWords());
	let editor: TextEditor | undefined = $state();
	let frame: HTMLElement | undefined = $state();
	let asking: AbortController | undefined;
	let timers: ReturnType<typeof setTimeout>[] = [];

	const labels = $derived<Label[] | null>(
		reading && (reading.problem ? null : labelsFor(reading, names, added))
	);
	const actions = $derived(read ? actionsFor(read.text, read.reading, names) : []);

	function stop() {
		asking?.abort();
		asking = undefined;
		timers.forEach(clearTimeout);
		timers = [];
	}

	async function ask(typed: string, typedAt: number) {
		asking = new AbortController();
		const { signal } = asking;
		let answer: Reading;
		try {
			answer = await readUnsaved(id, typed, signal);
		} catch {
			// The text can still be saved, only without knowing what hledger makes of it.
			isUnanswered = !signal.aborted;
			return;
		}
		if (signal.aborted) {
			return;
		}
		if (answer.problem) {
			waiting = null;
			const wait = typedAt + COMPLAIN_AFTER - performance.now();
			timers.push(
				setTimeout(() => {
					reading = answer;
					problem = answer.problem;
				}, wait)
			);
			return;
		}
		reading = answer;
		read = { text: typed, reading: answer };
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
			isUnanswered = false;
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
			void editor.edit(action.edit);
			if (action.wanted) {
				wanted = action.wanted;
				editor.openList();
			}
		}
	}

	function suggest(place: TypingPlace) {
		return suggestFor(
			{ ...place, wanted },
			{
				names,
				words,
				present: accountsIn(text),
				onnew: (category) => (added = [...new Set([...added, category])])
			}
		);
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
		wrongLine={quiet ? null : (problem?.line ?? null)}
		paint={(line, number) => paintLine(line, number, id)}
		indent="    "
		{suggest}
		onclosed={() => (wanted = null)}
		{onsubmit}
		bind:this={editor}
	/>
	{#if actions.length > 0}
		<div class="ui-editor__actions" role="group" aria-label="Change the text">
			{#each actions as action (action.id)}
				<Button
					data-action={action.id}
					disabled={problem !== null || isUnanswered}
					onclick={() => press(action.id)}
				>
					{action.name}
				</Button>
			{/each}
		</div>
	{/if}
	<div role="status">
		{#if problem && !quiet}
			<div class="ui-editor__problem" data-ui="editor-problem">
				<p>hledger can't read this yet:</p>
				<Reason reason={problem.message} />
			</div>
		{/if}
	</div>
</div>
