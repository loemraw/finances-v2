<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Props {
		tone?: 'neutral' | 'status' | 'error';
		class?: string;
		children: Snippet;
	}

	let { tone = 'neutral', class: className, children }: Props = $props();

	const role = $derived(tone === 'error' ? 'alert' : tone === 'status' ? 'status' : undefined);
	const classes = $derived(
		className ? `ui-notice ui-notice--${tone} ${className}` : `ui-notice ui-notice--${tone}`
	);
</script>

<div class={classes} data-ui="notice" data-tone={tone} {role}>
	{@render children()}
</div>
