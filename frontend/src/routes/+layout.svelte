<script lang="ts">
	import '$lib/design/tokens.css';
	import '$lib/design/patterns.css';
	import '$lib/design/custom.css';

	import { onMount, type Snippet } from 'svelte';
	import { page } from '$app/state';
	import { initTheme } from '$lib/design/theme.svelte';
	import { AppShell } from '$lib/ui';

	let { children }: { children: Snippet } = $props();

	onMount(() => {
		initTheme();
	});
</script>

<AppShell currentPath={page.url.pathname}>
	{@render children()}
</AppShell>
