<!--
	Shows the page that is open as SvelteKit does. Its data is replaced as a whole, and at once with
	the address and the page. Around it is the app's layout, for the tests that need it.
-->
<script lang="ts">
	import type { Component, Snippet } from 'svelte';
	import { page, shown } from './fake-kit.svelte';

	let {
		Layout
	}: { Layout: Component<{ data: Record<string, unknown>; children: Snippet }> | null } = $props();

	const Page = $derived(shown.Page);
</script>

{#snippet content()}
	<Page data={page.data} bind:this={shown.instance} />
{/snippet}

{#if Layout}
	<Layout data={page.data}>{@render content()}</Layout>
{:else}
	{@render content()}
{/if}
