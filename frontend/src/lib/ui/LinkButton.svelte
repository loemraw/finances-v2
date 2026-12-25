<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Props {
		href: string;
		variant?: 'secondary' | 'primary';
		class?: string;
		children: Snippet;
	}

	let { href, variant = 'secondary', class: className, children }: Props = $props();

	const classes = $derived(
		className ? `ui-button ui-button--${variant} ${className}` : `ui-button ui-button--${variant}`
	);
</script>

<a {href} class={classes} data-ui="link-button" data-variant={variant}>
	{@render children()}
</a>
