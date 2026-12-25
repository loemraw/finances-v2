<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Props {
		/** Null is the same as disabled. */
		href: string | null;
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

	const isOff = $derived(disabled || href === null);
	const classes = $derived(
		className ? `ui-button ui-button--${variant} ${className}` : `ui-button ui-button--${variant}`
	);
</script>

<a
	href={isOff ? undefined : href}
	role={isOff ? 'link' : undefined}
	aria-disabled={isOff ? 'true' : undefined}
	class={classes}
	data-ui="link-button"
	data-variant={variant}
>
	{@render children()}
</a>
