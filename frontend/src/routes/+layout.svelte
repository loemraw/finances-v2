<script lang="ts">
	import '$lib/design/tokens.css';
	import '$lib/design/patterns.css';
	import '$lib/design/custom.css';

	import { onMount } from 'svelte';
	import { navigating, page } from '$app/state';
	import { initTheme } from '$lib/design/theme.svelte';
	import { AppShell } from '$lib/ui';
	import AlertsNotice from './banks/AlertsNotice.svelte';
	import UnsavedNotice from './transactions/UnsavedNotice.svelte';
	import type { LayoutProps } from './$types';

	let { data, children }: LayoutProps = $props();

	const isMoving = $derived(navigating.to !== null);
	let isSlow = $state(false);

	onMount(() => {
		initTheme();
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
	{#if isSlow}
		<p class="ui-loading" role="status"><span>Loading…</span></p>
	{/if}
	<AlertsNotice alerts={data.alerts} />
	<!-- The list of transactions shows it itself, above the rows. -->
	{#if page.url.pathname !== '/transactions'}
		<UnsavedNotice />
	{/if}
	{@render children()}
</AppShell>
