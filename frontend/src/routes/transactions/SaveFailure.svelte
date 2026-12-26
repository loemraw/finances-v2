<script lang="ts">
	import { Reason } from '$lib/ui';
	import type { Told } from './unsaved.svelte';

	let { what, reason }: Told = $props();
</script>

{#if reason.includes('\n')}
	<div>
		<p>{what}</p>
		<Reason {reason} />
	</div>
{:else}
	<p>{what} {reason}</p>
{/if}
