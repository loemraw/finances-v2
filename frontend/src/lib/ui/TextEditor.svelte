<script lang="ts">
	import { onMount } from 'svelte';
	import type { Editor, EditorOptions, Label } from './editor';
	import TextField from './TextField.svelte';

	interface Props extends Pick<EditorOptions, 'paint' | 'indent' | 'onsubmit'> {
		label: string;
		value: string;
		/** What's said at the ends of the lines. With null, what was said doesn't hold any more. */
		labels: Label[] | null;
		/** The line to underline because something is wrong there. */
		wrongLine: number | null;
	}

	let { label, value = $bindable(), labels, wrongLine, paint, indent, onsubmit }: Props = $props();

	const id = $props.id();
	/** Undefined while it loads. With null it can't, and there's a plain field instead. */
	let editor = $state.raw<Editor | null>();
	let frame: HTMLElement | undefined = $state();
	/** The text in the editor. */
	let shown = '';

	const description = $derived(
		(labels ?? []).map(({ line, text }) => `Line ${line}: ${text}.`).join(' ')
	);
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
					indent,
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

	$effect(() => {
		if (editor && value !== shown) {
			shown = value;
			editor.replace(value);
		}
	});

	$effect(() => {
		editor?.label(labels);
	});

	$effect(() => {
		editor?.mark(wrongLine);
	});
</script>

{#if editor === null}
	<TextField {label} mono multiline {rows} bind:value />
{:else}
	<!-- For text whose lines are to stay as they are, with colors and with labels at their ends. -->
	<div class="ui-field" data-ui="field">
		<span class="ui-field__label" data-ui="field-label" id="{id}-label">{label}</span>
		<div class="ui-editor" data-ui="editor" bind:this={frame}></div>
		<p class="ui-editor__labels" id="{id}-labels">{description}</p>
	</div>
{/if}
