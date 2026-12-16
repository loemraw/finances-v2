<script lang="ts">
	import { onMount } from 'svelte';
	import { api, unwrap, type Health } from '$lib/api/client';
	import { Button, KeyValueList, Notice, PageHeader, type KeyValueItem } from '$lib/ui';

	let health = $state<Health | null>(null);
	let loading = $state(true);
	let error = $state<string | null>(null);

	const healthItems = $derived.by<KeyValueItem[]>(() => {
		if (!health) {
			return [];
		}
		return [
			{ term: 'API status', value: health.status },
			{ term: 'Version', value: health.version, mono: true },
			{
				term: 'Ledger HEAD commit',
				value: health.head_commit_id !== null ? `#${health.head_commit_id}` : 'empty',
				mono: true
			},
			{ term: 'Total commits', value: String(health.commit_count), mono: true }
		];
	});

	async function loadHealth() {
		loading = true;
		error = null;
		try {
			health = await unwrap(api.GET('/api/health'));
		} catch (err) {
			error = err instanceof Error ? err.message : 'Unable to reach backend API';
		} finally {
			loading = false;
		}
	}

	onMount(() => {
		void loadHealth();
	});
</script>

<PageHeader title="finances-v2" lead="Local stack health and ledger status.">
	{#snippet actions()}
		<Button onclick={loadHealth}>Refresh status</Button>
	{/snippet}
</PageHeader>

<section class="ui-surface" data-ui="surface" aria-label="System health">
	{#if error}
		<Notice tone="error">{error}</Notice>
	{:else if loading && !health}
		<Notice tone="status">Checking local stack health…</Notice>
	{:else if health}
		<KeyValueList items={healthItems} />
	{/if}
</section>
