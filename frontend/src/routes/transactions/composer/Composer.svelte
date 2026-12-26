<script lang="ts">
	import { onDestroy, untrack } from 'svelte';
	import { Reason, TextEditor, type Label } from '$lib/ui';
	import { readUnsaved, type Names, type Reading } from '../data';
	import { labelsFor } from './labels';
	import { paintLine } from './paint';

	interface Props {
		text: string;
		names: Names;
		/** Something else says already what's wrong. */
		quiet: boolean;
		onsubmit: () => void;
	}

	let { text = $bindable(), names, quiet, onsubmit }: Props = $props();

	/** How long after the last key hledger is asked, and how long after that it may complain. */
	const READ_AFTER = 300;
	const COMPLAIN_AFTER = 1000;

	/** hledger's last answer. It may be about an earlier text. */
	let reading = $state.raw<Reading | null>(null);
	/** What hledger can't read, once the person has paused. */
	let problem = $state.raw<Reading['problem']>(null);
	let asking: AbortController | undefined;
	let timers: ReturnType<typeof setTimeout>[] = [];

	const labels = $derived<Label[] | null>(
		reading && (reading.problem ? null : labelsFor(reading, names))
	);

	function stop() {
		asking?.abort();
		timers.forEach(clearTimeout);
		timers = [];
	}

	async function read(typed: string, typedAt: number) {
		asking = new AbortController();
		const { signal } = asking;
		let answer: Reading;
		try {
			answer = await readUnsaved(typed, signal);
		} catch {
			// The text can still be saved, only without knowing what hledger makes of it.
			return;
		}
		if (signal.aborted) {
			return;
		}
		if (answer.problem) {
			const wait = typedAt + COMPLAIN_AFTER - performance.now();
			timers.push(
				setTimeout(() => {
					reading = answer;
					problem = answer.problem;
				}, wait)
			);
		} else {
			reading = answer;
		}
	}

	let isFirst = true;
	$effect(() => {
		const typed = text;
		untrack(() => {
			stop();
			problem = null;
			// What was opened is complete, so nobody has to wait.
			const [typedAt, delay] = isFirst ? [-Infinity, 0] : [performance.now(), READ_AFTER];
			isFirst = false;
			timers.push(setTimeout(() => void read(typed, typedAt), delay));
		});
	});

	onDestroy(stop);
</script>

<div class="ui-stack ui-stack--sm">
	<TextEditor
		label="hledger text"
		bind:value={text}
		{labels}
		wrongLine={quiet ? null : (problem?.line ?? null)}
		paint={paintLine}
		indent="    "
		{onsubmit}
	/>
	<div role="status">
		{#if problem && !quiet}
			<div class="ui-editor__problem" data-ui="editor-problem">
				<p>hledger can't read this yet:</p>
				<Reason reason={problem.message} />
			</div>
		{/if}
	</div>
</div>
