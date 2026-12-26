<script lang="ts">
	interface Props {
		text: string;
		/** What it is, for screen readers. */
		label: string;
		class?: string;
	}

	let { text, label, class: className }: Props = $props();

	const classes = $derived(className ? `ui-code ${className}` : 'ui-code');
	let block: HTMLElement | undefined = $state();

	$effect(() => {
		// Not every browser lets the keyboard reach something only because it scrolls.
		if (block) {
			block.tabIndex = 0;
		}
	});
</script>

<!-- Lines from the books or about them, which never wrap. This scrolls sideways instead. -->
<pre class={classes} data-ui="code" role="group" aria-label={label} bind:this={block}>{text}</pre>
