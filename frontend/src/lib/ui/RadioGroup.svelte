<script lang="ts">
	interface Props {
		label: string;
		value: string;
		options: { value: string; label: string }[];
		class?: string;
	}

	let { label, value = $bindable(), options, class: className }: Props = $props();

	const name = $props.id();
	const classes = $derived(className ? `ui-radio-group ${className}` : 'ui-radio-group');
</script>

<fieldset class={classes} data-ui="radio-group">
	<legend class="ui-field__label" data-ui="field-label">{label}</legend>
	<div class="ui-radio-group__options" data-ui="radio-options">
		{#each options as option (option.value)}
			<label class="ui-radio" data-ui="radio">
				<input
					type="radio"
					class="ui-radio__control"
					data-ui="radio-control"
					{name}
					value={option.value}
					bind:group={value}
				/>
				<span class="ui-radio__label" data-ui="radio-label">{option.label}</span>
			</label>
		{/each}
	</div>
</fieldset>
