<script lang="ts">
	import { onMount, tick } from 'svelte';
	import type { Edit, Editor, EditorOptions, Label, SeenLabel } from './editor';
	import TextField from './TextField.svelte';

	interface Props extends Pick<
		EditorOptions,
		| 'paint'
		| 'hidden'
		| 'wholeAt'
		| 'isListed'
		| 'indent'
		| 'suggest'
		| 'onclosed'
		| 'oncursor'
		| 'onsubmit'
	> {
		label: string;
		value: string;
		/** What's said at the ends of the lines. With null, what still holds of what was said stays. */
		labels: Label[] | null;
		/** The line to underline because something is wrong there. */
		wrongLine: number | null;
	}

	let {
		label,
		value = $bindable(),
		labels,
		wrongLine,
		paint,
		hidden,
		wholeAt,
		isListed,
		indent,
		suggest,
		onclosed,
		oncursor,
		onsubmit
	}: Props = $props();

	const id = $props.id();
	/** Undefined while it loads. With null it can't, and there's a plain field instead. */
	let editor = $state.raw<Editor | null>();
	let frame: HTMLElement | undefined = $state();
	let plain: HTMLElement | undefined = $state();
	/** The labels that can be seen, where they are now. */
	let seen = $state.raw<SeenLabel[]>([]);
	/** The text in the editor. */
	let shown = '';

	const description = $derived(seen.map(({ line, text }) => `Line ${line}: ${text}.`).join(' '));
	const rows = $derived(Math.min(Math.max(value.split('\n').length + 1, 4), 16));

	onMount(() => {
		let isGone = false;
		void import('./editor').then(
			({ createEditor }) => {
				if (isGone || !frame) {
					return;
				}
				shown = value;
				editor = createEditor({
					parent: frame,
					text: value,
					attributes: {
						class: 'ui-editor__text',
						'aria-labelledby': `${id}-label`,
						'aria-describedby': `${id}-labels`
					},
					paint,
					hidden,
					wholeAt,
					isListed,
					indent,
					suggest,
					onclosed,
					oncursor,
					onlabels: (labels) => {
						seen = labels;
					},
					onchange: (text) => {
						shown = text;
						value = text;
					},
					onsubmit: () => onsubmit()
				});
			},
			() => {
				editor = null;
			}
		);
		return () => {
			isGone = true;
			editor?.destroy();
		};
	});

	/** Change the text. With a place for the cursor, someone goes on typing there. */
	export async function edit(change: Edit): Promise<void> {
		if (editor) {
			editor.edit(change);
			if (change.cursor) {
				editor.focus();
			}
			return;
		}
		const pieces = [...change.changes].sort((a, b) => b.from - a.from);
		for (const { from, to = from, insert = '' } of pieces) {
			value = value.slice(0, from) + insert + value.slice(to);
		}
		await tick();
		const field = plain?.querySelector('textarea');
		if (field && change.cursor) {
			const { from, to } =
				change.cursor === 'end' ? { from: value.length, to: value.length } : change.cursor;
			field.focus();
			field.setSelectionRange(from, to);
		}
	}

	/** Take away what doesn't hold any more, which until then keeps its place. */
	export function closeGaps(): void {
		editor?.closeGaps();
	}

	export function openList(): void {
		editor?.openList();
	}

	export function focus(): void {
		(editor ?? plain?.querySelector('textarea'))?.focus();
	}

	$effect(() => {
		if (editor && value !== shown) {
			shown = value;
			editor.replace(value);
			seen = [];
		}
	});

	$effect(() => {
		if (labels) {
			editor?.label(labels);
		}
	});

	$effect(() => {
		editor?.mark(wrongLine);
	});
</script>

{#if editor === null}
	<div bind:this={plain}><TextField {label} mono multiline {rows} bind:value /></div>
{:else}
	<!-- For text whose lines are to stay as they are, with colors and with labels at their ends. -->
	<div class="ui-field" data-ui="field">
		<span class="ui-field__label" data-ui="field-label" id="{id}-label">{label}</span>
		<div class="ui-editor" data-ui="editor" bind:this={frame}></div>
		<p class="ui-editor__labels" id="{id}-labels">{description}</p>
	</div>
{/if}
