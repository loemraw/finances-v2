<script lang="ts">
	import { onDestroy, tick, type Snippet } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import { formatDate, formatQuantity } from '$lib/format';
	import { Button, focusLost, LoadProblem, Notice, Reason, SelectField, Table } from '$lib/ui';
	import type { Account, RegisterEntry } from './data';
	import type { HoldingHistory } from './pages';

	interface Props {
		account: Account;
		/** The chosen asset. */
		asset: string;
		/** The chosen asset's history, or the last one's until that arrives. */
		history: HoldingHistory;
		/** The result of a delete. */
		notice: Snippet;
		/** The page shows figures from before a save, so nothing can be deleted going by them. */
		isStale: boolean;
		/** Whether anything on the page is being saved. */
		busy: boolean;
		onchoose: (asset: string) => Promise<void>;
		onolder: () => Promise<void>;
		onconfirm: () => void;
		ondeleted: (entry: RegisterEntry) => Promise<void>;
	}

	let {
		account,
		asset,
		history,
		notice,
		isStale,
		busy = $bindable(),
		onchoose,
		onolder,
		onconfirm,
		ondeleted
	}: Props = $props();

	let confirmingId = $state<string | null>(null);
	/** The entry's text when the question opened. Only that text is deleted. */
	let asked: Promise<string> | null = null;
	let deleteError = $state<string | null>(null);
	let section: HTMLElement | undefined = $state();
	let deleting = $state(false);
	let loadingOlder = $state(false);
	let olderError = $state<string | null>(null);
	let isGone = false;

	const entries = $derived(history.entries);
	const isArchived = $derived(account.closed !== null);
	const options = $derived(
		account.holdings.map((holding) => ({ value: holding.asset, label: holding.asset }))
	);

	async function textOf(entryId: string): Promise<string> {
		const entry = await unwrap(
			api.GET('/api/entries/{entry_id}', { params: { path: { entry_id: entryId } } })
		);
		return entry.text;
	}

	async function confirm(entry: RegisterEntry) {
		confirmingId = entry.id;
		deleteError = null;
		const asking = (asked = textOf(entry.id));
		asking.catch((err: unknown) => {
			if (asked === asking) {
				deleteError = reasonFor(err);
			}
		});
		onconfirm();
		await tick();
		section?.querySelector<HTMLElement>('[data-confirm]')?.focus();
	}

	async function keep(entry: RegisterEntry) {
		confirmingId = null;
		await tick();
		section?.querySelector<HTMLElement>(`[data-delete="${CSS.escape(entry.id)}"]`)?.focus();
	}

	async function remove(entry: RegisterEntry) {
		if (busy || asked === null) {
			return;
		}
		busy = deleting = true;
		deleteError = null;
		try {
			const expected = await asked;
			await unwrap(
				api.DELETE('/api/entries/{entry_id}', {
					params: { path: { entry_id: entry.id } },
					body: { expected }
				})
			);
			if (isGone) {
				return;
			}
			// The question stays until the page has changed, and goes with its entry.
			await ondeleted(entry);
			confirmingId = null;
			section?.querySelector<HTMLElement>('h2')?.focus();
		} catch (err) {
			deleteError = reasonFor(err);
		} finally {
			if (!isGone) {
				busy = deleting = false;
			}
		}
	}

	async function showOlder() {
		loadingOlder = true;
		olderError = null;
		const count = entries?.length ?? 0;
		try {
			await onolder();
		} catch (err) {
			olderError = reasonFor(err);
		}
		loadingOlder = false;
		if (history.next === null) {
			await focusLost(() => section?.querySelectorAll<HTMLElement>('[data-entry]')[count]);
		}
	}

	onDestroy(() => {
		isGone = true;
	});

	$effect(() => {
		void asset;
		void isStale;
		confirmingId = null;
	});
</script>

<section class="ui-section" bind:this={section}>
	<div class="ui-section__header">
		<h2 class="ui-section__title" tabindex="-1">History</h2>
		{#if options.length > 1}
			<SelectField
				label="Holding"
				class="ui-field--inline"
				{options}
				disabled={busy}
				bind:value={() => asset, (value) => void onchoose(value)}
			/>
		{/if}
	</div>
	{@render notice()}
	{#if history.problem !== null}
		<LoadProblem
			reason={history.problem}
			disabled={busy}
			onretry={() => onchoose(asset)}
			findLoaded={() => section?.querySelector('h2')}
		/>
	{:else if entries === null}
		<p>The history couldn't be loaded.</p>
	{:else if entries.length === 0}
		<p>Nothing recorded yet.</p>
	{:else}
		<Table label="History" class="ui-table--history">
			<thead>
				<tr>
					<th scope="col" data-fold="hide">Date</th>
					<th scope="col" data-fold="main">Description</th>
					<th scope="col" class="ui-table__number" data-fold="figure">Change</th>
					<th scope="col" class="ui-table__number" data-fold="hide">Balance</th>
					<td data-fold="hide"></td>
				</tr>
			</thead>
			<tbody>
				{#each entries as entry, index (entry.id)}
					{@const date = formatDate(entry.date)}
					<tr tabindex="-1" data-entry>
						<td data-fold="detail">{date}</td>
						<td data-fold="main">{entry.description}</td>
						<td class="ui-table__number" data-fold="figure">
							{formatQuantity(entry.change, history.asset)}
						</td>
						<td class="ui-table__number ui-table__balance" data-fold="detail">
							{formatQuantity(entry.balance, history.asset)}
						</td>
						<td class="ui-table__action" data-fold="action">
							{#if entry.is_update && !isArchived}
								<Button
									aria-label="Delete entry for {date}"
									data-delete={entry.id}
									disabled={busy || isStale || history.asset !== asset}
									onclick={() => confirm(entry)}
								>
									Delete
								</Button>
							{/if}
						</td>
					</tr>
					{#if confirmingId === entry.id}
						<tr class="ui-table__confirm">
							<td colspan="5" data-fold="all">
								<div
									class="ui-stack ui-stack--sm"
									role="group"
									aria-labelledby="confirm-{entry.id}"
									tabindex="-1"
									data-confirm
								>
									<p id="confirm-{entry.id}">
										Delete the entry of <span class="ui-amount"
											>{formatQuantity(entry.balance, history.asset)} {history.asset}</span
										>
										for {date}?
										{#if index === 0}
											It is the current quantity, which goes back to <span class="ui-amount"
												>{formatQuantity(entries[1]?.balance ?? '0', history.asset)}</span
											>.
										{/if}
									</p>
									{#if deleteError}
										<Notice tone="error"><Reason reason={deleteError} /></Notice>
									{/if}
									<div class="ui-form__actions">
										<Button disabled={busy && !deleting} onclick={() => remove(entry)}
											>Delete entry</Button
										>
										<Button disabled={busy} onclick={() => keep(entry)}>Keep entry</Button>
									</div>
								</div>
							</td>
						</tr>
					{/if}
				{/each}
			</tbody>
		</Table>
		{#if olderError}
			<Notice tone="error"><Reason reason={olderError} /></Notice>
		{/if}
		{#if history.next !== null}
			<div class="ui-table-footer">
				<Button
					disabled={busy || isStale || loadingOlder || history.asset !== asset}
					onclick={showOlder}
				>
					Show older
				</Button>
			</div>
		{/if}
	{/if}
</section>
