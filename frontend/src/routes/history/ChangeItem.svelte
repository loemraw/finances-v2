<script lang="ts">
	import { formatMoment } from '$lib/format';
	import { Button, Notice, Reason, Words } from '$lib/ui';
	import { readDiff, type Change } from './changes';

	interface Props {
		change: Change;
		undoing: boolean;
		disabled: boolean;
		/** Why it couldn't be undone. */
		error: string | null;
		onundo: () => void;
	}

	let { change, undoing, disabled, error, onundo }: Props = $props();

	/** Longer changes start closed. */
	const MOST_LINES = 16;

	const id = $props.id();
	/** A file that only came or went, without any text, has nothing to show. */
	const files = $derived(readDiff(change.diff).filter((file) => file.lines.length > 0));
	const lineCount = $derived(files.reduce((count, file) => count + file.lines.length, 0));
	const isLong = $derived(lineCount > MOST_LINES);
	let isOpen = $state(false);

	const SIGNS = { added: '+', removed: '\u2212', same: ' ', gap: ' ' };
</script>

<li class="ui-changes__item" tabindex="-1" data-change>
	<div class="ui-changes__header">
		<div class="ui-changes__what">
			<h2 id="{id}-title" class="ui-changes__title"><Words text={change.message} /></h2>
			<time class="ui-changes__time" datetime={change.at}>{formatMoment(change.at)}</time>
		</div>
		{#if change.undone}
			<p class="ui-changes__undone">Undone</p>
		{:else if change.can_undo}
			<div class="ui-form__actions">
				<span class="ui-form__saving" aria-live="polite">{undoing ? 'Undoing…' : ''}</span>
				<Button aria-describedby="{id}-title" disabled={disabled && !undoing} onclick={onundo}>
					Undo
				</Button>
			</div>
		{/if}
	</div>
	{#if error}
		<Notice tone="error"><Reason reason={error} /></Notice>
	{/if}
	{#if isLong}
		<div>
			<Button aria-expanded={isOpen} onclick={() => (isOpen = !isOpen)}>
				{isOpen ? 'Hide what changed' : `Show what changed (${lineCount} lines)`}
			</Button>
		</div>
	{/if}
	{#if !isLong || isOpen}
		{#each files as file (file.name)}
			<div class="ui-diff">
				<p class="ui-diff__file">{file.name}</p>
				<!-- Kept on one line, because every line break in it would show. -->
				<pre class="ui-diff__lines">{#each file.lines as { kind, text }, index (index)}<span
							class="ui-diff__line"
							data-kind={kind}>{SIGNS[kind]} {text}</span
						>{/each}</pre>
			</div>
		{/each}
	{/if}
</li>
