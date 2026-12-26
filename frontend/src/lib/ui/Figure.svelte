<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Props {
		label: string;
		value: string;
		tone?: 'neutral' | 'warning';
		class?: string;
		children?: Snippet;
	}

	let { label, value, tone = 'neutral', class: className, children }: Props = $props();

	const classes = $derived(className ? `ui-figure ${className}` : 'ui-figure');
</script>

<div class={classes} data-ui="figure" data-tone={tone}>
	<span class="ui-figure__label" data-ui="figure-label">{label}</span>
	<strong class="ui-figure__value" data-ui="figure-value">{value}</strong>
	{#if children}
		<div class="ui-figure__notes" data-ui="figure-notes">
			{@render children()}
		</div>
	{/if}
</div>
