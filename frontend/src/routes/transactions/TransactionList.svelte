<script lang="ts">
	import { onDestroy, onMount, tick, untrack } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import { searchAddress } from '$lib/navigation';
	import { Button, Notice, Table } from '$lib/ui';
	import {
		groupCategories,
		loadCategories,
		loadList,
		loadRows,
		readFailure,
		TO_REVIEW,
		type ListPage,
		type Names
	} from './data';
	import { refreshAfter, show } from './shown';
	import TransactionRow from './TransactionRow.svelte';
	import { tellFailure } from './unsaved.svelte';

	interface Props {
		/** What the page shows first. It refreshes itself after a save. */
		initial: Extract<ListPage, { state: 'ready' }>;
		/** What own accounts are called. */
		accounts: Names['accounts'];
	}

	let { initial, accounts }: Props = $props();

	const { q } = untrack(() => initial);
	let categories = $state.raw(untrack(() => initial.categories));
	const names = $derived<Names>({ accounts, categories });
	const groups = $derived(groupCategories(names));
	let list = $state.raw(untrack(() => initial.list));
	/** What was saved, if the rows don't show it themselves. */
	let done = $state<string | null>(null);
	/** What was saved before a load failed, so the page still shows the books from before it. */
	let stale = $state<string | null>(null);
	/** How many rows are saving. They don't wait for each other. */
	let rowsSaving = $state(0);
	let marking = $state(false);
	let markError = $state<string | null>(null);
	let loadingOlder = $state(false);
	let olderError = $state<string | null>(null);
	let body: HTMLElement | undefined = $state();
	let started = 0;
	let shown = 0;
	let isGone = false;

	const isStale = $derived(stale !== null);

	/** Load the rows that are shown again, keeping them if that fails. */
	async function refresh(saved: string, isNewCategory: boolean) {
		const refreshing = ++started;
		const focused = document.activeElement?.closest<HTMLElement>('[data-transaction]')?.dataset;
		const place = list.transactions.findIndex(({ id }) => id === focused?.transaction);
		done = null;
		try {
			const [next, nextCategories] = await Promise.all([
				loadRows(q, list.transactions.length),
				isNewCategory ? loadCategories() : categories
			]);
			// Each load has every change from before it started, so an older one adds nothing.
			if (refreshing > shown) {
				shown = refreshing;
				stale = null;
				list = next;
				categories = nextCategories;
			}
		} catch {
			if (refreshing > shown) {
				stale = saved;
			}
		}
		await tick();
		if (place >= 0) {
			focusRow(focused?.transaction, place);
		}
	}

	/** Keep the focus where it was. What had it may be gone, or its row, once it's reviewed. */
	function focusRow(id: string | undefined, place: number) {
		if (isGone || document.activeElement !== document.body) {
			return;
		}
		const isThere = list.transactions.some((transaction) => transaction.id === id);
		const next = isThere
			? id
			: list.transactions[Math.min(place, list.transactions.length - 1)]?.id;
		if (next) {
			body
				?.querySelector<HTMLElement>(
					`[data-transaction="${CSS.escape(next)}"] ${isThere ? '[data-details]' : ':is(select, button)'}`
				)
				?.focus();
		}
	}

	async function finish(saved: string) {
		await refreshAfter(saved);
		done = saved;
		await focusResult();
	}

	async function refreshAgain() {
		await refresh(stale ?? '', true);
		if (stale === null) {
			markError = null;
		}
		await focusResult();
	}

	async function focusResult() {
		await tick();
		if (!isGone) {
			(body?.querySelector<HTMLElement>('[data-result]') ?? document.querySelector('h1'))?.focus();
		}
	}

	async function markAll() {
		if (marking) {
			return;
		}
		const { to_review_found: count, to_review_version: version } = list;
		marking = true;
		markError = done = null;
		try {
			await unwrap(api.POST('/api/transactions/review', { body: { q, version } }));
			await finish(`Marked ${count} as reviewed.`);
		} catch (err) {
			// Not `readFailure`'s own words: the backend says here that others are to review.
			const failure = { ...readFailure(err), reason: reasonFor(err) };
			const attempt = { title: `What “${q}” finds`, done: 'marked as reviewed' };
			tellFailure(isGone, attempt, failure, (reason) => (markError = reason));
			// There may be others now, and the number on the button should be right.
			await refreshAfter(
				failure.isUnclear ? "It isn't clear whether they were marked." : 'Nothing was marked.'
			);
		}
		marking = false;
	}

	async function showOlder() {
		if (list.next === null || loadingOlder) {
			return;
		}
		loadingOlder = true;
		olderError = null;
		const from = list;
		try {
			const older = await loadList(q, { before: list.next });
			if (list === from) {
				// What's to review stays as it was when these rows were loaded, for "Mark all".
				const transactions = [...from.transactions, ...older.transactions];
				list = { ...from, next: older.next, transactions };
			}
		} catch (err) {
			olderError = reasonFor(err);
		}
		loadingOlder = false;
	}

	onMount(() => show(refresh, initial.askedAt));

	onDestroy(() => {
		isGone = true;
	});
</script>

<div bind:this={body}>
	{#if list.to_review > 0}
		<div class="ui-toolbar">
			<a class="ui-inline-link" href="/transactions?q={TO_REVIEW}">{list.to_review} to review</a>
			{#if q && list.to_review_found > 0}
				<Button disabled={isStale || rowsSaving > 0} onclick={markAll}>
					Mark all {list.to_review_found} as reviewed
				</Button>
			{/if}
		</div>
	{/if}

	{#if markError}
		<div class="ui-section"><Notice tone="error">{markError}</Notice></div>
	{/if}

	{#if stale !== null}
		<div class="ui-section" tabindex="-1" data-result>
			<Notice tone="status">
				<div class="ui-stack ui-stack--sm">
					<p>
						{stale} But the page couldn't refresh. What's shown is from before.
					</p>
					<div><Button onclick={refreshAgain}>Try again</Button></div>
				</div>
			</Notice>
		</div>
	{:else if done !== null}
		<div class="ui-section" tabindex="-1" data-result>
			<Notice tone="status"
				>{done} You can undo it on the <a href="/history">History</a> page.</Notice
			>
		</div>
	{/if}

	{#if list.transactions.length === 0}
		{#if q}
			<p>Nothing found</p>
			<p><a class="ui-inline-link" href={searchAddress('')}>All transactions</a></p>
		{:else}
			<p>No transactions yet</p>
		{/if}
	{:else}
		<Table label="Transactions" class="ui-table--transactions">
			<thead>
				<tr>
					<th scope="col" data-fold="hide">Date</th>
					<th scope="col" data-fold="main">Payee</th>
					<th scope="col" data-fold="hide">Category</th>
					<th scope="col" data-fold="hide">Account</th>
					<th scope="col" class="ui-table__number" data-fold="figure">Amount</th>
					<td data-fold="hide"></td>
				</tr>
			</thead>
			<tbody>
				<!-- One the books have no id for yet, because something is wrong with them. -->
				{#each list.transactions as transaction, index (transaction.id || index)}
					<TransactionRow
						{transaction}
						{names}
						{groups}
						disabled={isStale || marking}
						bind:rowsSaving
						onsaved={refreshAfter}
						ondeleted={finish}
					/>
				{/each}
			</tbody>
		</Table>
		{#if olderError}
			<Notice tone="error">{olderError}</Notice>
		{/if}
		{#if list.next !== null}
			<div class="ui-table-footer">
				<Button disabled={loadingOlder || isStale || marking || rowsSaving > 0} onclick={showOlder}>
					Show older
				</Button>
			</div>
		{/if}
	{/if}
</div>
