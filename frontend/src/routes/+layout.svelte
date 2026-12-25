<script lang="ts">
	import '$lib/design/tokens.css';
	import '$lib/design/patterns.css';
	import '$lib/design/custom.css';

	import { onMount, type Snippet } from 'svelte';
	import { preloadData } from '$app/navigation';
	import { navigating, page } from '$app/state';
	import { api } from '$lib/api/client';
	import { initTheme } from '$lib/design/theme.svelte';
	import { AppShell } from '$lib/ui';

	let { children }: { children: Snippet } = $props();

	const isMoving = $derived(navigating.to !== null);
	let isSlow = $state(false);

	/**
	 * SvelteKit keeps the page it loaded when someone pointed at a link, which a save makes old.
	 * It keeps only one, so preloading the page that is open, which needs no request, drops it.
	 * `invalidate` would drop it too, but would also cancel a move that has already started.
	 */
	function dropPreloaded({ request }: { request: Request }) {
		if (request.method !== 'GET') {
			void preloadData(page.url.href);
		}
	}

	onMount(() => {
		initTheme();
		const saves = {
			onRequest: dropPreloaded,
			onResponse: dropPreloaded,
			onError: dropPreloaded
		};
		api.use(saves);
		return () => api.eject(saves);
	});

	$effect(() => {
		if (!isMoving) {
			return;
		}
		const timer = setTimeout(() => (isSlow = true), 500);
		return () => {
			clearTimeout(timer);
			isSlow = false;
		};
	});
</script>

<AppShell currentPath={page.url.pathname}>
	{@render children()}
	{#if isSlow}
		<p class="ui-loading" role="status">Loading…</p>
	{/if}
</AppShell>
