<script lang="ts">
	import { onMount } from 'svelte';
	import { api, unwrap, type Health } from '$lib/api/client';

	let health: Health | null = $state(null);
	let loading = $state(true);
	let error: string | null = $state(null);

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

<h1>finances-v2</h1>
<p>Infrastructure and verification scaffold (plain HTML).</p>

<p>
	<button type="button" onclick={loadHealth}>Refresh status</button>
</p>

{#if error}
	<p role="alert">{error}</p>
{:else if loading && !health}
	<p role="status">Checking local stack health…</p>
{:else if health}
	<dl>
		<dt>API status</dt>
		<dd>{health.status}</dd>
		<dt>Version</dt>
		<dd>{health.version}</dd>
		<dt>Ledger HEAD commit</dt>
		<dd>{health.head_commit_id !== null ? `#${health.head_commit_id}` : 'empty'}</dd>
		<dt>Total commits</dt>
		<dd>{health.commit_count}</dd>
	</dl>
{/if}
