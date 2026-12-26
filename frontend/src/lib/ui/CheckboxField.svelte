<script lang="ts">
	interface Props {
		label: string;
		checked: boolean;
		hint?: string;
		class?: string;
	}

	let { label, checked = $bindable(), hint, class: className }: Props = $props();

	const id = $props.id();
	const classes = $derived(className ? `ui-checkbox ${className}` : 'ui-checkbox');
</script>

<div class={classes} data-ui="checkbox-field">
	<input
		id="{id}-control"
		type="checkbox"
		class="ui-checkbox__control"
		data-ui="checkbox-control"
		aria-describedby={hint ? `${id}-hint` : undefined}
		bind:checked
	/>
	<label class="ui-checkbox__label" data-ui="field-label" for="{id}-control">{label}</label>
	{#if hint}
		<p id="{id}-hint" class="ui-checkbox__hint" data-ui="field-hint">{hint}</p>
	{/if}
</div>
