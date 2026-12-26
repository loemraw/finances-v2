<script lang="ts">
	interface Props {
		label: string;
		/** Exact decimals. They only become the length of the bar here, and nothing is read off it. */
		value: string;
		max: string;
		class?: string;
	}

	let { label, value, max, class: className }: Props = $props();

	const classes = $derived(className ? `ui-progress ${className}` : 'ui-progress');
</script>

<progress
	class={classes}
	data-ui="progress"
	aria-label={label}
	value={Math.max(Number(value), 0)}
	max={Math.max(Number(max), Number.MIN_VALUE)}
></progress>
