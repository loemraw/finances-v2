<script lang="ts">
	import type { HTMLInputAttributes } from 'svelte/elements';

	interface Props {
		label: string;
		/** Shown in brackets after the label, such as "optional". */
		qualifier?: string;
		value: string;
		type?: 'text' | 'date';
		error?: string;
		hint?: string;
		mono?: boolean;
		multiline?: boolean;
		suggestions?: string[];
		inputmode?: HTMLInputAttributes['inputmode'];
		max?: string;
		maxlength?: number;
		class?: string;
	}

	let {
		label,
		qualifier,
		value = $bindable(),
		type = 'text',
		error,
		hint,
		mono = false,
		multiline = false,
		suggestions,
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
		autocomplete: 'off' as const,
		'aria-invalid': error ? ('true' as const) : undefined,
		'aria-describedby': error ? `${id}-error` : hint ? `${id}-hint` : undefined
	});
</script>

<div class={classes} data-ui="field" data-invalid={error ? 'true' : undefined}>
	<label class="ui-field__label" data-ui="field-label" for={control.id}>
		{label}{#if qualifier}<span class="ui-field__qualifier">{` (${qualifier})`}</span>{/if}
	</label>
	{#if multiline}
		<textarea {...control} rows="4" {maxlength} bind:value></textarea>
	{:else if type === 'date'}
		<input {...control} type="date" {max} bind:value />
	{:else}
		<input
			{...control}
			type="text"
			{inputmode}
			{maxlength}
			list={suggestions ? `${id}-suggestions` : undefined}
			bind:value
		/>
	{/if}
	{#if suggestions}
		<datalist id="{id}-suggestions">
			{#each suggestions as suggestion (suggestion)}
				<option value={suggestion}></option>
			{/each}
		</datalist>
	{/if}
	{#if error}
		<p id="{id}-error" class="ui-field__error" data-ui="field-error">{error}</p>
	{/if}
	{#if hint}
		<p id="{id}-hint" class="ui-field__hint" data-ui="field-hint">{hint}</p>
	{/if}
</div>
