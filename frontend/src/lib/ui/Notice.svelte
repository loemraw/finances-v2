<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Props {
		tone?: 'neutral' | 'status' | 'error';
		/** What it's in tells screen readers about it already. */
		announced?: boolean;
		class?: string;
		children: Snippet;
	}

	let { tone = 'neutral', announced = false, class: className, children }: Props = $props();

	const role = $derived(
		announced ? undefined : tone === 'error' ? 'alert' : tone === 'status' ? 'status' : undefined
	);
	const classes = $derived(
		className ? `ui-notice ui-notice--${tone} ${className}` : `ui-notice ui-notice--${tone}`
	);
</script>

<div class={classes} data-ui="notice" data-tone={tone} {role}>
	{@render children()}
</div>
