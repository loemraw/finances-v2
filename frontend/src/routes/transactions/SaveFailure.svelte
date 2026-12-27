<script lang="ts">
	import { CodeBlock, Reason, Words } from '$lib/ui';
	import type { Told } from './unsaved.svelte';

	let { what, reason, typed }: Told = $props();
</script>

{#if reason.includes('\n')}
	<div>
		<p><Words text={what} /></p>
		<Reason {reason} />
	</div>
{:else}
	<p><Words text="{what} {reason}" /></p>
{/if}
{#if typed !== undefined}
	<CodeBlock label="What you typed" text={typed} />
{/if}
