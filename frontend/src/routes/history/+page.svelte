<script lang="ts">
	import { onDestroy, tick } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { reload } from '$lib/moves';
	import { Button, focusLost, LoadProblem, Notice, PageHeader, Reason } from '$lib/ui';
	import ChangeItem from './ChangeItem.svelte';
	import {
		loadChanges,
		loadHistoryPage,
		type Change,
		type Changes,
		type HistoryPage
	} from './changes';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	/** What the page shows. It refreshes itself after an undo. */
	let page: HistoryPage = $derived(data);
	/** The newest changes, and the older ones that were asked for since. */
	let list = $derived<Changes | null>(page.state === 'ready' ? page.list : null);
	let undoing = $state<string | null>(null);
	/** Why the last undo failed, at the change it was for. */
	let undoError = $state.raw<{ id: string; reason: string } | null>(null);
	/** What was undone. */
	let done = $state<string | null>(null);
	/** The load after an undo failed, so the page still shows the history from before it. */
	let isStale = $state(false);
	let loadingOlder = $state(false);
	let olderError = $state<string | null>(null);
	let body: HTMLElement | undefined = $state();
	let isGone = false;

	/** Load the history again after an undo, keeping what is shown if that fails. */
	async function refresh() {
		const next = await loadHistoryPage();
		if (isGone) {
			return;
		}
		undoing = null;
		isStale = next.state === 'failed';
		if (!isStale) {
			page = next;
		}
		await tick();
		body?.querySelector<HTMLElement>('[data-result]')?.focus();
	}

	async function undo(change: Change) {
		if (undoing !== null || isStale) {
			return;
		}
		undoing = change.id;
		undoError = null;
		done = null;
		try {
			await unwrap(
				api.POST('/api/history/{change_id}/undo', { params: { path: { change_id: change.id } } })
			);
		} catch (err) {
			undoError = { id: change.id, reason: reasonFor(err) };
			undoing = null;
			return;
		}
		if (!isGone) {
			done = change.message;
			await refresh();
		}
		undoing = null;
	}

	async function showOlder() {
		if (!list?.next) {
			return;
		}
		loadingOlder = true;
		olderError = null;
		const shown = list;
		const count = shown.changes.length;
		try {
			const older = await loadChanges(list.next);
			if (list === shown) {
				list = { changes: [...shown.changes, ...older.changes], next: older.next };
			}
		} catch (err) {
			olderError = reasonFor(err);
		}
		loadingOlder = false;
		if (list !== shown && list?.next === null) {
			await focusLost(() => body?.querySelectorAll<HTMLElement>('[data-change]')[count]);
		}
	}

	onDestroy(() => {
		isGone = true;
	});
</script>

<div bind:this={body}>
	<PageHeader title="History" lead="Every change to your books, newest first." />

	<BooksProblem problem={page.problem} />

	{#if page.state === 'failed'}
		{#if page.reason !== page.problem}
			<LoadProblem reason={page.reason} onretry={reload} />
		{/if}
	{:else if list}
		{#if done !== null}
			<div class="ui-section" tabindex="-1" data-result>
				<Notice tone="status">
					{#if isStale}
						<div class="ui-stack ui-stack--sm">
							<p>
								Undone: {done}, but the page couldn't refresh. The changes shown are from before.
							</p>
							<div><Button onclick={refresh}>Try again</Button></div>
						</div>
					{:else}
						Undone: {done}
					{/if}
				</Notice>
			</div>
		{/if}
		<ol class="ui-changes">
			{#each list.changes as change (change.id)}
				<ChangeItem
					{change}
					undoing={undoing === change.id}
					disabled={undoing !== null || isStale}
					error={undoError?.id === change.id ? undoError.reason : null}
					onundo={() => undo(change)}
				/>
			{/each}
		</ol>
		{#if olderError}
			<Notice tone="error"><Reason reason={olderError} /></Notice>
		{/if}
		{#if list.next !== null}
			<div class="ui-table-footer">
				<Button disabled={loadingOlder || undoing !== null || isStale} onclick={showOlder}
					>Show older</Button
				>
			</div>
		{/if}
	{/if}
</div>
