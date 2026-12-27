<script lang="ts" module>
	export interface RadioOption {
		value: string;
		label: string;
	}
</script>

<script lang="ts">
	interface Props {
		label: string;
		value: string;
		options: RadioOption[];
		class?: string;
	}

	let { label, value = $bindable(), options, class: className }: Props = $props();

	const id = $props.id();
	const classes = $derived(className ? `ui-radio ${className}` : 'ui-radio');
</script>

<fieldset class={classes} data-ui="radio-field">
	<legend class="ui-field__label" data-ui="field-label">{label}</legend>
	{#each options as option (option.value)}
		<label class="ui-radio__option" data-ui="radio-option">
			<input
				type="radio"
				name="{id}-choice"
				class="ui-radio__control"
				data-ui="radio-control"
				value={option.value}
				bind:group={value}
			/>
			{option.label}
		</label>
	{/each}
</fieldset>
