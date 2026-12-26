<script lang="ts">
	/** Why something failed. What hledger says has lines that only line up in its own font. */
	let { text }: { text: string } = $props();
</script>

{#if text.includes('\n')}
	<pre class="ui-code">{text}</pre>
{:else}
	<p>{text}</p>
{/if}
