<script lang="ts">
	import type { HTMLInputAttributes } from 'svelte/elements';

	interface Props {
		label: string;
		labelHidden?: boolean;
		placeholder?: string;
		/** Shown in brackets after the label, such as "optional". */
		qualifier?: string;
		value: string;
		type?: 'text' | 'date' | 'search';
		error?: string;
		hint?: string;
		mono?: boolean;
		multiline?: boolean;
		/** How many lines of a multiline field show without scrolling. */
		rows?: number;
		inputmode?: HTMLInputAttributes['inputmode'];
		max?: string;
		maxlength?: number;
		class?: string;
	}

	let {
		label,
		labelHidden = false,
		placeholder,
		qualifier,
		value = $bindable(),
		type = 'text',
		error,
		hint,
		mono = false,
		multiline = false,
		rows = 4,
		inputmode,
		max,
		maxlength,
		class: className
	}: Props = $props();

	const id = $props.id();
	const classes = $derived(className ? `ui-field ${className}` : 'ui-field');
	const control = $derived({
		id: `${id}-control`,
		class: mono ? 'ui-field__control ui-field__control--mono' : 'ui-field__control',
		'data-ui': 'field-control',
		// Neither an amount nor hledger text is something a phone should correct.
		...(mono && { autocapitalize: 'off' as const, autocorrect: 'off' as const, spellcheck: false }),
		autocomplete: 'off' as const,
		'aria-invalid': error ? ('true' as const) : undefined,
		'aria-describedby': error ? `${id}-error` : hint ? `${id}-hint` : undefined
	});
</script>

<div class={classes} data-ui="field" data-invalid={error ? 'true' : undefined}>
	<label
		class="ui-field__label"
		class:ui-announced={labelHidden}
		data-ui="field-label"
		for={control.id}
	>
		{label}{#if qualifier}<span class="ui-field__qualifier">{` (${qualifier})`}</span>{/if}
	</label>
	{#if multiline}
		<textarea {...control} {rows} {maxlength} bind:value></textarea>
	{:else if type === 'date'}
		<input {...control} type="date" {max} bind:value />
	{:else}
		<input {...control} {type} {placeholder} {inputmode} {maxlength} bind:value />
	{/if}
	{#if error}
		<p id="{id}-error" class="ui-field__error" data-ui="field-error">{error}</p>
	{/if}
	{#if hint}
		<p id="{id}-hint" class="ui-field__hint" data-ui="field-hint">{hint}</p>
	{/if}
</div>
