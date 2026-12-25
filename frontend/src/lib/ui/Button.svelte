<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { HTMLButtonAttributes } from 'svelte/elements';

	interface Props extends Omit<HTMLButtonAttributes, 'class' | 'style'> {
		variant?: 'secondary' | 'primary' | 'text';
		type?: 'button' | 'submit' | 'reset';
		disabled?: boolean;
		class?: string;
		children: Snippet;
	}

	let {
		variant = 'secondary',
		type = 'button',
		disabled = false,
		class: className,
		children,
		...rest
	}: Props = $props();

	const classes = $derived(
		className ? `ui-button ui-button--${variant} ${className}` : `ui-button ui-button--${variant}`
	);
</script>

<button {type} {disabled} class={classes} data-ui="button" data-variant={variant} {...rest}>
	{@render children()}
</button>
