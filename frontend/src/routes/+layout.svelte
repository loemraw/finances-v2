<script lang="ts">
	import '$lib/design/tokens.css';
	import '$lib/design/patterns.css';
	import '$lib/design/custom.css';

	import { onMount, type Snippet } from 'svelte';
	import { page } from '$app/state';
	import { initTheme } from '$lib/design/theme.svelte';
	import { AppShell, type NavItem } from '$lib/ui';

	let { children }: { children: Snippet } = $props();

	const primaryNav: NavItem[] = [
		{ label: 'Accounts', href: '/accounts' },
		{ label: 'Transactions', href: '/transactions' },
		{ label: 'Budgets', href: '/budgets' }
	];

	onMount(() => {
		initTheme();
	});
</script>

<AppShell currentPath={page.url.pathname} navItems={primaryNav}>
	{@render children()}
</AppShell>
