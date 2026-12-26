<script lang="ts">
	import { onMount, type Snippet } from 'svelte';
	import { showErrors } from './focus';

	interface Props {
		tone?: 'neutral' | 'status' | 'error';
		/** What it's in tells screen readers about it already. */
		announced?: boolean;
		class?: string;
		children: Snippet;
	}

	let { tone = 'neutral', announced = false, class: className, children }: Props = $props();

	let element: HTMLElement | undefined = $state();

	onMount(() => {
		if (tone === 'error') {
			showErrors(element?.closest('form'));
		}
	});

	const role = $derived(
		announced ? undefined : tone === 'error' ? 'alert' : tone === 'status' ? 'status' : undefined
	);
	const classes = $derived(
		className ? `ui-notice ui-notice--${tone} ${className}` : `ui-notice ui-notice--${tone}`
	);
</script>

<div class={classes} bind:this={element} data-ui="notice" data-tone={tone} {role}>
	{@render children()}
</div>
