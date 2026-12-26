<script lang="ts">
	import { onDestroy, tick } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { reload } from '$lib/moves';
	import { Button, LoadProblem, Notice, PageHeader } from '$lib/ui';
	import ChangeItem from './ChangeItem.svelte';
	import { loadChanges, type Change, type Changes } from './changes';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	/** The newest changes, and the older ones that were asked for since. */
	let list = $derived<Changes | null>(data.state === 'ready' ? data.list : null);
	let undoing = $state<string | null>(null);
	/** Why the last undo failed, at the change it was for. */
	let undoError = $state.raw<{ id: string; reason: string } | null>(null);
	let done = $state<string | null>(null);
	let loadingOlder = $state(false);
	let olderError = $state<string | null>(null);
	let body: HTMLElement | undefined = $state();
	let isGone = false;

	async function undo(change: Change) {
		if (undoing !== null) {
			return;
		}
		undoing = change.id;
		undoError = null;
		done = null;
		try {
			await unwrap(
				api.POST('/api/history/{change_id}/undo', { params: { path: { change_id: change.id } } })
			);
			if (isGone) {
				return;
			}
			await reload();
			done = `Undone: ${change.message}`;
			await tick();
			body?.querySelector<HTMLElement>('[data-result]')?.focus();
		} catch (err) {
			undoError = { id: change.id, reason: reasonFor(err) };
		} finally {
			undoing = null;
		}
	}

	async function showOlder() {
		if (!list?.next) {
			return;
		}
		loadingOlder = true;
		olderError = null;
		const shown = list;
		try {
			const older = await loadChanges(list.next);
			if (list === shown) {
				list = { changes: [...shown.changes, ...older.changes], next: older.next };
			}
		} catch (err) {
			olderError = reasonFor(err);
		}
		loadingOlder = false;
	}

	onDestroy(() => {
		isGone = true;
	});
</script>

<div bind:this={body}>
	<PageHeader title="History" lead="Every change to your books, newest first." />

	<BooksProblem problem={data.problem} />

	{#if data.state === 'failed'}
		{#if data.reason !== data.problem}
			<LoadProblem reason={data.reason} onretry={reload} />
		{/if}
	{:else if list}
		{#if done !== null}
			<div class="ui-section" tabindex="-1" data-result>
				<Notice tone="status">{done}</Notice>
			</div>
		{/if}
		<ol class="ui-changes">
			{#each list.changes as change (change.id)}
				<ChangeItem
					{change}
					undoing={undoing === change.id}
					disabled={undoing !== null}
					error={undoError?.id === change.id ? undoError.reason : null}
					onundo={() => undo(change)}
				/>
			{/each}
		</ol>
		{#if olderError}
			<Notice tone="error">{olderError}</Notice>
		{/if}
		{#if list.next !== null}
			<div class="ui-table-footer">
				<Button disabled={loadingOlder || undoing !== null} onclick={showOlder}>Show older</Button>
			</div>
		{/if}
	{/if}
</div>
