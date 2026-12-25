<script lang="ts" module>
	export interface SelectOption {
		value: string;
		label: string;
	}
</script>

<script lang="ts">
	interface Props {
		label: string;
		value: string;
		options: SelectOption[];
		hint?: string;
		disabled?: boolean;
		class?: string;
	}

	let {
		label,
		value = $bindable(),
		options,
		hint,
		disabled = false,
		class: className
	}: Props = $props();

	const id = $props.id();
	const classes = $derived(className ? `ui-field ${className}` : 'ui-field');
</script>

<div class={classes} data-ui="field">
	<label class="ui-field__label" data-ui="field-label" for="{id}-control">{label}</label>
	<select
		id="{id}-control"
		class="ui-field__control"
		data-ui="field-control"
		aria-describedby={hint ? `${id}-hint` : undefined}
		{disabled}
		bind:value
	>
		{#each options as option (option.value)}
			<option value={option.value}>{option.label}</option>
		{/each}
	</select>
	{#if hint}
		<p id="{id}-hint" class="ui-field__hint" data-ui="field-hint">{hint}</p>
	{/if}
</div>
