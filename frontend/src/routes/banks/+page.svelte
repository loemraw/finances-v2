<script lang="ts">
	import { onDestroy, tick } from 'svelte';
	import { api, unwrap } from '$lib/api/client';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { reload } from '$lib/moves';
	import { Button, LoadProblem, Notice, PageHeader } from '$lib/ui';
	import ConnectionSection from './ConnectionSection.svelte';
	import { loadBanksPage, type Connection } from './data';
	import TokenForm from './TokenForm.svelte';
	import type { PageProps } from './$types';

	interface Result {
		/** The connection it's about, or null if it's about them all. */
		at: string | null;
		text: string | null;
	}

	let { data }: PageProps = $props();

	/** What the page shows. It refreshes itself after a change. */
	let page = $derived(data);
	let result = $state.raw<Result | null>(null);
	/** The load after a change failed, so the page may show what was there before it. */
	let isStale = $state(false);
	let busy = $state(false);
	let isConnecting = $state(false);
	let body: HTMLElement | undefined = $state();
	let isGone = false;

	const connections = $derived(page.state === 'ready' ? page.connections : []);
	const accounts = $derived(page.state === 'ready' ? page.accounts : []);
	const free = $derived.by(() => {
		const kept = new Set(connections.flatMap((c) => c.accounts.map((at) => at.account)));
		return accounts.filter((account) => account.closed === null && !kept.has(account.id));
	});

	async function refresh() {
		const next = await loadBanksPage();
		if (isGone) {
			return;
		}
		isStale = next.state === 'failed';
		if (!isStale) {
			page = next;
		}
	}

	async function focusOnResult() {
		await tick();
		body?.querySelector<HTMLElement>('[data-result]')?.focus();
	}

	async function refreshAgain() {
		await refresh();
		if (!isStale && result?.text == null) {
			body?.querySelector<HTMLElement>('h1')?.focus();
		} else {
			await focusOnResult();
		}
	}

	/** Show what a change led to: at once at its connection, and everywhere after a refresh. */
	async function finish(next: Result, change: (shown: Connection[]) => Connection[]) {
		if (isGone) {
			return;
		}
		if (page.state === 'ready') {
			page = { ...page, connections: change(page.connections) };
		}
		await refresh();
		result = next;
		if (next.text !== null || isStale) {
			await focusOnResult();
		}
	}

	async function connect(token: string) {
		busy = true;
		result = null;
		try {
			const added = await unwrap(api.POST('/api/connections/simplefin', { body: { token } }));
			isConnecting = false;
			await finish({ at: null, text: `Connected ${added.name}.` }, (shown) => [...shown, added]);
		} finally {
			busy = false;
		}
	}

	function finishAt(id: string, text: string | null, changed: Connection | null) {
		return finish({ at: changed && id, text }, (shown) =>
			shown.flatMap((connection) => {
				if (connection.id !== id) {
					return [connection];
				}
				return changed ? [changed] : [];
			})
		);
	}

	async function cancelConnecting() {
		isConnecting = false;
		await tick();
		body?.querySelector<HTMLElement>('[data-connect]')?.focus();
	}

	onDestroy(() => {
		isGone = true;
	});
</script>

<div bind:this={body}>
	<PageHeader title="Banks">
		{#snippet actions()}
			{#if connections.length > 0}
				<Button
					data-connect
					aria-expanded={isConnecting ? 'true' : undefined}
					disabled={busy || isStale}
					onclick={() => (isConnecting = true)}>Connect SimpleFIN</Button
				>
			{/if}
		{/snippet}
	</PageHeader>

	<BooksProblem problem={page.problem} />

	{#if page.state === 'failed'}
		{#if page.reason !== page.problem}
			<LoadProblem reason={page.reason} onretry={reload} />
		{/if}
	{:else}
		{#if isStale}
			<div class="ui-section" tabindex="-1" data-result>
				<Notice tone="status">
					<div class="ui-stack ui-stack--sm">
						<p>
							{result?.text ?? 'That worked'}{result?.text?.endsWith('.') ? '' : '.'} But the page couldn't
							refresh, so it may show what was there before.
						</p>
						<div><Button onclick={refreshAgain}>Try again</Button></div>
					</div>
				</Notice>
			</div>
		{:else if result?.at === null && result.text !== null}
			<div class="ui-section" tabindex="-1" data-result>
				<Notice tone="status">{result.text}</Notice>
			</div>
		{/if}

		{#if connections.length === 0}
			<div class="ui-section">
				<p>No banks connected yet</p>
				<TokenForm title="Connect SimpleFIN" action="Connect" {busy} onuse={connect} />
			</div>
		{:else if isConnecting}
			<div class="ui-section">
				<TokenForm
					title="Connect SimpleFIN"
					action="Connect"
					{busy}
					startsHere
					onuse={connect}
					oncancel={cancelConnecting}
				/>
			</div>
		{/if}

		{#each connections as connection (connection.id)}
			<ConnectionSection
				{connection}
				{accounts}
				{free}
				banks={page.banks}
				result={!isStale && result?.at === connection.id ? result.text : null}
				bind:busy
				{isStale}
				onstart={() => (result = null)}
				ondone={(text, changed) => finishAt(connection.id, text, changed)}
			/>
		{/each}
	{/if}
</div>
