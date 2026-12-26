<script lang="ts">
	import CodeBlock from './CodeBlock.svelte';
	import Words from './Words.svelte';

	/** Why something failed: a sentence, or hledger's message with its own lines. */
	let { reason }: { reason: string } = $props();
</script>

{#if reason.includes('\n')}
	<!-- It marks places in the lines above, so those never wrap. -->
	<CodeBlock text={reason} label="hledger's message" />
{:else}
	<p><Words text={reason} /></p>
{/if}
