<script lang="ts">
	import { onDestroy, onMount, tick, untrack } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import { formatMoney } from '$lib/format';
	import { searchAddress } from '$lib/navigation';
	import { Button, Notice, Table, Words } from '$lib/ui';
	import {
		amountSearch,
		groupCategories,
		HELP_ADDRESS,
		loadCategories,
		loadEntry,
		loadList,
		loadRows,
		readFailure,
		TO_REVIEW,
		type ListPage,
		type Names
	} from './data';
	import { keepText, keptIds } from './kept.svelte';
	import SaveOutcome from './SaveOutcome.svelte';
	import { refreshAfter, show, takeAdded, type Outcome } from './shown';
	import TransactionRow from './TransactionRow.svelte';
	import { tellFailure } from './unsaved.svelte';

	interface Props {
		/** What the page shows first. It refreshes itself after a save. */
		initial: Extract<ListPage, { state: 'ready' }>;
		/** What own accounts are called. */
		accounts: Names['accounts'];
		/** The list says so itself, and what to do about it. */
		isNothingFound: boolean;
	}

	let { initial, accounts, isNothingFound = $bindable() }: Props = $props();

	const NOTHING: Outcome = { text: '', isSaved: false };

	const { q, figure } = untrack(() => initial);
	let categories = $state.raw(untrack(() => initial.categories));
	const names = $derived<Names>({ accounts, categories });
	const groups = $derived(groupCategories(names));
	let list = $state.raw(untrack(() => initial.list));
	/** What was saved last. */
	let done = $state.raw<Outcome | null>(null);
	/** What was saved before a load failed, so the page still shows the books from before it. */
	let stale = $state.raw<Outcome | null>(null);
	/** How many rows are saving. They don't wait for each other. */
	let rowsSaving = $state(0);
	let marking = $state(false);
	let markError = $state<string | null>(null);
	let loadingOlder = $state(false);
	let olderError = $state<string | null>(null);
	let body: HTMLElement | undefined = $state();
	let result: HTMLElement | undefined = $state();
	let lastFocused: HTMLElement | null = null;
	let started = 0;
	let shown = 0;
	let isGone = false;

	const isStale = $derived(stale !== null);
	const isEmpty = $derived(list.transactions.length === 0);
	const amount = $derived(amountSearch(q));

	$effect(() => {
		isNothingFound = isEmpty && q !== '' && q !== TO_REVIEW;
	});

	/** Load the rows that are shown again, keeping them if that fails. */
	async function refresh(outcome: Outcome) {
		const refreshing = ++started;
		const focused = findFocus();
		const id = focused?.closest<HTMLElement>('[data-transaction]')?.dataset.transaction;
		const place = list.transactions.findIndex((transaction) => transaction.id === id);
		try {
			const [next, nextCategories] = await Promise.all([
				loadRows(q, list.transactions.length, figure !== null),
				outcome.isNewCategory ? loadCategories() : categories
			]);
			// Each load has every change from before it started, so an older one adds nothing.
			if (refreshing > shown) {
				shown = refreshing;
				stale = null;
				list = next;
				categories = nextCategories;
				void letGo();
			}
			done = outcome.isSaved ? outcome : null;
		} catch {
			if (refreshing > shown) {
				stale = outcome;
			}
		}
		await tick();
		if (outcome.focus && !isGone && isWithin(focused, id)) {
			findIn(outcome.focus, '[data-details]')?.focus();
		}
		// A button that is only waiting for its save gets the focus back from its row.
		if (place >= 0 && !(focused?.isConnected && stale === null)) {
			focusRow(id, place);
		}
	}

	/** What has the focus, or had it until a save made that something that can't be pressed. */
	function findFocus(): Element | null {
		const { activeElement } = document;
		return activeElement === document.body && lastFocused?.matches(':disabled')
			? lastFocused
			: activeElement;
	}

	/** Keep the focus where it was. What had it may be gone, or its row, once it's reviewed. */
	function focusRow(id: string | undefined, place: number) {
		if (isGone || document.activeElement !== document.body) {
			return;
		}
		if (list.transactions.length === 0) {
			focusResult();
		} else if (list.transactions.some((transaction) => transaction.id === id)) {
			findIn(id, '[data-details]')?.focus();
		} else {
			focusControl(Math.min(place, list.transactions.length - 1));
		}
	}

	/** The picker of a row, or its first button if it has none. */
	function focusControl(place: number) {
		findIn(list.transactions[place]?.id, ':is(select, button)')?.focus();
	}

	function findIn(id: string | undefined, selector: string) {
		return id
			? body?.querySelector<HTMLElement>(`[data-transaction="${CSS.escape(id)}"] ${selector}`)
			: null;
	}

	/** Whether the focus is still in the rows of a transaction, or nowhere because they are gone. */
	function isWithin(focused: Element | null, id: string | undefined): boolean {
		const { activeElement, body: page } = document;
		return id !== undefined && (activeElement === focused || activeElement === page);
	}

	/** Forget what was typed for transactions that are gone, which nobody could get back to. */
	async function letGo() {
		const isShown = (id: string) => list.transactions.some((transaction) => transaction.id === id);
		for (const id of keptIds().filter((kept) => !isShown(kept))) {
			try {
				await loadEntry(id);
			} catch (err) {
				if (readFailure(err, [404]).isStale) {
					keepText(id, null);
				}
			}
		}
	}

	async function refreshAgain() {
		await refresh({ ...(stale ?? NOTHING), isNewCategory: true });
		if (stale === null) {
			markError = null;
		}
		await tick();
		focusResult();
	}

	/** What the list says about a save, or the heading if it says nothing. Nothing scrolls. */
	function focusResult() {
		if (!isGone) {
			const target = stale || done ? result : document.querySelector('h1');
			target?.focus({ preventScroll: true });
		}
	}

	async function markAll() {
		if (marking) {
			return;
		}
		const { to_review_found: count, to_review_version: version } = list;
		marking = true;
		markError = null;
		try {
			await unwrap(
				api.POST('/api/transactions/review', {
					params: { query: { counted: figure !== null || undefined } },
					body: { q, version }
				})
			);
			await refreshAfter({ text: `Marked ${count} as reviewed`, isSaved: true, canUndo: true });
			await tick();
			// The button is gone, unless someone went on while it was saved.
			if (document.activeElement === document.body || !document.activeElement?.isConnected) {
				focusResult();
			}
		} catch (err) {
			// Not `readFailure`'s own words: the backend says here that others are to review.
			const failure = { ...readFailure(err), reason: reasonFor(err) };
			const attempt = { title: `What “${q}” finds`, done: 'marked as reviewed' };
			tellFailure(isGone, attempt, failure, (told) => (markError = told.reason));
			// There may be others now, and the number on the button should be right.
			await refreshAfter({
				text: failure.isUnclear ? "It isn't clear whether they were marked" : 'Nothing was marked',
				isSaved: false
			});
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
			const older = await loadList(q, { before: list.next, counted: figure !== null });
			if (list === from) {
				// What's to review stays as it was when these rows were loaded, for "Mark all".
				const transactions = [...from.transactions, ...older.transactions];
				list = { ...from, next: older.next, transactions };
				await tick();
				if (isAtOlder()) {
					focusControl(from.transactions.length);
				}
			}
		} catch (err) {
			olderError = reasonFor(err);
		}
		loadingOlder = false;
	}

	/** Whether the focus is still where "Show older" was pressed. */
	function isAtOlder(): boolean {
		const { activeElement } = document;
		return activeElement === document.body || !!activeElement?.closest('[data-older]');
	}

	onMount(() => {
		void letGo();
		done = takeAdded();
		if (done) {
			void tick().then(focusResult);
		}
		return show(refresh, initial.askedAt);
	});

	onDestroy(() => {
		isGone = true;
	});
</script>

<div
	onfocusin={({ target }) => (lastFocused = target instanceof HTMLElement ? target : null)}
	bind:this={body}
>
	{#if figure && list.counted_total != null}
		{@const count = list.counted_count}
		<div class="ui-counted">
			<p>
				<strong class="ui-counted__total">{formatMoney(list.counted_total, figure.main)}</strong> in {count}
				{count === 1 ? 'transaction' : 'transactions'}, for {figure.name}
			</p>
			<a class="ui-inline-link" href={searchAddress(q)}>Show without this</a>
		</div>
	{/if}

	{#if list.to_review > 0}
		<div class="ui-toolbar">
			<a class="ui-inline-link" href="/transactions?q={TO_REVIEW}">{list.to_review} to review</a>
			{#if q && list.to_review_found > 0}
				<Button disabled={isStale || rowsSaving > 0} onclick={markAll}>
					Mark {list.to_review_found > 1 ? 'all ' : ''}{list.to_review_found} as reviewed
				</Button>
			{/if}
		</div>
	{/if}

	{#if markError}
		<div class="ui-section"><Notice tone="error"><Words text={markError} /></Notice></div>
	{/if}

	{#if isEmpty}
		{#if q === ''}
			<p>No transactions yet</p>
		{:else}
			<div class="ui-stack ui-stack--sm">
				<p>{q === TO_REVIEW ? 'Nothing left to review' : 'Nothing found'}</p>
				{#if amount !== null}
					<p>
						<a class="ui-inline-link" href={searchAddress(amount)}>Search for the amount {q}</a>
					</p>
				{/if}
				{#if isNothingFound}
					<p>
						<a class="ui-inline-link" href={HELP_ADDRESS} target="_blank" rel="noreferrer"
							>Search help</a
						>
					</p>
				{/if}
				<p><a class="ui-inline-link" href={searchAddress('')}>All transactions</a></p>
			</div>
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
						main={figure?.main ?? null}
						disabled={isStale || marking}
						bind:rowsSaving
						onsaved={refreshAfter}
					/>
				{/each}
			</tbody>
		</Table>
		{#if olderError}
			<Notice tone="error"><Words text={olderError} /></Notice>
		{/if}
		{#if list.next !== null}
			<div class="ui-table-footer" data-older>
				<Button disabled={loadingOlder || isStale || marking || rowsSaving > 0} onclick={showOlder}>
					Show older
				</Button>
			</div>
		{/if}
	{/if}

	<SaveOutcome {stale} {done} onretry={refreshAgain} bind:element={result} />
</div>
