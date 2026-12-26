<script lang="ts">
	import { Notice } from '$lib/ui';
	import type { Problem } from './data';

	let { problem }: { problem: Problem } = $props();
</script>

<Notice tone="error">
	<p>{problem.message}</p>
	{#if problem.url}
		<a class="ui-inline-link" href={problem.url} target="_blank" rel="noreferrer">
			Fix it at SimpleFIN
		</a>
	{/if}
</Notice>
