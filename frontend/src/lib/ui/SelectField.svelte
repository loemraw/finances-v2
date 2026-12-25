<script lang="ts" module>
	export interface SelectOption {
		value: string;
		label: string;
	}
</script>

<script lang="ts">
	interface Props {
		label: string;
		/** Shown in brackets after the label, such as "optional". */
		qualifier?: string;
		value: string;
		options: SelectOption[];
		error?: string;
		hint?: string;
		disabled?: boolean;
		class?: string;
	}

	let {
		label,
		qualifier,
		value = $bindable(),
		options,
		error,
		hint,
		disabled = false,
		class: className
	}: Props = $props();

	const id = $props.id();
	const classes = $derived(className ? `ui-field ${className}` : 'ui-field');
</script>

<div class={classes} data-ui="field" data-invalid={error ? 'true' : undefined}>
	<label class="ui-field__label" data-ui="field-label" for="{id}-control">
		{label}{#if qualifier}<span class="ui-field__qualifier">{` (${qualifier})`}</span>{/if}
	</label>
	<select
		id="{id}-control"
		class="ui-field__control"
		data-ui="field-control"
		aria-invalid={error ? 'true' : undefined}
		aria-describedby={error ? `${id}-error` : hint ? `${id}-hint` : undefined}
		{disabled}
		bind:value
	>
		{#each options as option (option.value)}
			<option value={option.value}>{option.label}</option>
		{/each}
	</select>
	{#if error}
		<p id="{id}-error" class="ui-field__error" data-ui="field-error">{error}</p>
	{/if}
	{#if hint}
		<p id="{id}-hint" class="ui-field__hint" data-ui="field-hint">{hint}</p>
	{/if}
</div>
