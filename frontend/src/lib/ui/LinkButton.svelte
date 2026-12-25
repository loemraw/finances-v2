<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Props {
		href: string;
		variant?: 'secondary' | 'primary';
		/** A disabled link stays in place but leads nowhere. */
		disabled?: boolean;
		class?: string;
		children: Snippet;
	}

	let {
		href,
		variant = 'secondary',
		disabled = false,
		class: className,
		children
	}: Props = $props();

	const classes = $derived(
		className ? `ui-button ui-button--${variant} ${className}` : `ui-button ui-button--${variant}`
	);
</script>

<a
	href={disabled ? undefined : href}
	role={disabled ? 'link' : undefined}
	aria-disabled={disabled ? 'true' : undefined}
	class={classes}
	data-ui="link-button"
	data-variant={variant}
>
	{@render children()}
</a>
