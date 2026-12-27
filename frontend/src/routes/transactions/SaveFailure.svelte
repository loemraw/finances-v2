<script lang="ts">
	import { Reason, Words } from '$lib/ui';
	import type { Told } from './unsaved.svelte';

	let { what, reason }: Told = $props();
</script>

{#if reason.includes('\n')}
	<div>
		<p><Words text={what} /></p>
		<Reason {reason} />
	</div>
{:else}
	<p><Words text="{what} {reason}" /></p>
{/if}
