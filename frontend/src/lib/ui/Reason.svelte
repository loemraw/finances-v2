<script lang="ts">
	/** Why something failed: a sentence, or hledger's message with its own lines. */
	let { reason }: { reason: string } = $props();

	let block: HTMLElement | undefined = $state();

	$effect(() => {
		// Not every browser lets the keyboard reach something only because it scrolls.
		if (block) {
			block.tabIndex = 0;
		}
	});
</script>

{#if reason.includes('\n')}
	<!-- hledger marks places in the lines above, so they never wrap. This scrolls sideways. -->
	<pre class="ui-code" role="group" aria-label="hledger's message" bind:this={block}>{reason}</pre>
{:else}
	<p>{reason}</p>
{/if}
