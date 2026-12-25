<!-- Gives a page its data as SvelteKit does: replaced as a whole, and at once with the address. -->
<script lang="ts">
	import type { Component } from 'svelte';
	import { page } from './fake-kit.svelte';

	let { Page }: { Page: Component<{ data: Record<string, unknown> }> } = $props();
</script>

<Page data={page.data} />
