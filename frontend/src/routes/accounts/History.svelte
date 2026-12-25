<script lang="ts">
	import { onDestroy, tick, untrack } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import { formatDate, formatQuantity } from '$lib/format';
	import { Button, Notice, SelectField, Table } from '$lib/ui';
	import { loadSnapshots, shortName, type Account, type Snapshot } from './data';
	import LoadProblem from './LoadProblem.svelte';

	const LIMIT = 100;

	interface Props {
		/** Reloaded by the page after every change, which reloads the history too. */
		account: Account;
		holdingId: number;
		status: string | null;
		/** Whether anything on the page is being saved. */
		busy: boolean;
		onclearstatus: () => void;
		ondeleted: (snapshot: Snapshot) => Promise<void>;
	}

	let {
		account,
		holdingId = $bindable(),
		status,
		busy = $bindable(),
		onclearstatus,
		ondeleted
	}: Props = $props();

	let snapshots = $state.raw<Snapshot[] | null>(null);
	let loadError = $state<string | null>(null);
	let confirmingId = $state<number | null>(null);
	let deleteError = $state<string | null>(null);
	let section: HTMLElement | undefined = $state();
	let deleting = $state(false);
	let isGone = false;
	let shownHoldingId: number | null = null;
	let latestLoad = 0;

	const isArchived = $derived(account.status === 'archived');
	const options = $derived(
		account.holdings.map((holding) => ({
			value: String(holding.id),
			label: shortName(holding.asset)
		}))
	);

	async function load() {
		const thisLoad = ++latestLoad;
		if (shownHoldingId !== holdingId) {
			// Another holding's quantities must not stand under this one's name.
			snapshots = null;
			confirmingId = null;
		}
		shownHoldingId = holdingId;
		loadError = null;
		try {
			const loaded = await loadSnapshots(account.id, holdingId, LIMIT);
			if (thisLoad === latestLoad) {
				snapshots = loaded;
			}
		} catch (err) {
			if (thisLoad === latestLoad) {
				snapshots = null;
				loadError = reasonFor(err);
			}
		}
	}

	async function confirm(snapshot: Snapshot) {
		confirmingId = snapshot.id;
		deleteError = null;
		onclearstatus();
		await tick();
		section?.querySelector<HTMLElement>('[data-confirm]')?.focus();
	}

	async function keep(snapshot: Snapshot) {
		confirmingId = null;
		await tick();
		section?.querySelector<HTMLElement>(`[data-delete="${snapshot.id}"]`)?.focus();
	}

	async function remove(snapshot: Snapshot) {
		if (busy) {
			return;
		}
		busy = deleting = true;
		deleteError = null;
		try {
			await unwrap(
				api.DELETE('/api/accounts/{account_id}/holdings/{holding_id}/snapshots/{snapshot_id}', {
					params: {
						path: {
							account_id: account.id,
							holding_id: snapshot.holding_id,
							snapshot_id: snapshot.id
						}
					}
				})
			);
			if (isGone) {
				return;
			}
			snapshots = snapshots?.filter((s) => s.id !== snapshot.id) ?? null;
			confirmingId = null;
			await ondeleted(snapshot);
			section?.querySelector<HTMLElement>('h2')?.focus();
		} catch (err) {
			deleteError = reasonFor(err);
		} finally {
			if (!isGone) {
				busy = deleting = false;
			}
		}
	}

	onDestroy(() => {
		isGone = true;
	});

	$effect(() => {
		void account;
		void holdingId;
		untrack(() => void load());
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
				bind:value={
					() => String(holdingId),
					(value) => {
						holdingId = Number(value);
						onclearstatus();
					}
				}
			/>
		{/if}
	</div>
	{#if status}
		<Notice tone="status">{status}</Notice>
	{/if}
	{#if loadError}
		<LoadProblem reason={loadError} disabled={busy} onretry={load} />
	{:else if snapshots === null}
		<p class="ui-loading">Loading…</p>
	{:else if snapshots.length === 0}
		<p>Nothing recorded yet.</p>
	{:else}
		<Table label="History" class="ui-table--history">
			<thead>
				<tr>
					<th scope="col" data-fold="main">As of</th>
					<th scope="col" class="ui-table__number" data-fold="figure">Quantity</th>
					<th scope="col" data-fold="hide">Entered by</th>
					<th scope="col" data-fold="hide">Note</th>
					<td data-fold="hide"></td>
				</tr>
			</thead>
			<tbody>
				{#each snapshots as snapshot, index (snapshot.id)}
					{@const date = formatDate(snapshot.as_of)}
					<tr>
						<td data-fold="main">{date}</td>
						<td class="ui-table__number" data-fold="figure">{formatQuantity(snapshot.quantity)}</td>
						<td data-fold="detail">{snapshot.source === 'manual' ? 'You' : 'Bank'}</td>
						<td class="ui-table__entry-note" data-fold="detail">{snapshot.note ?? ''}</td>
						<td class="ui-table__action" data-fold="action">
							{#if !isArchived}
								<Button
									variant="text"
									aria-label="Delete entry for {date}"
									data-delete={snapshot.id}
									disabled={busy}
									onclick={() => confirm(snapshot)}
								>
									Delete
								</Button>
							{/if}
						</td>
					</tr>
					{#if confirmingId === snapshot.id}
						<tr class="ui-table__confirm">
							<td colspan="5" data-fold="all">
								<div
									class="ui-stack ui-stack--sm"
									role="group"
									aria-labelledby="confirm-{snapshot.id}"
									tabindex="-1"
									data-confirm
								>
									<p id="confirm-{snapshot.id}">
										Delete the entry for {date}?
										{#if index === 0}
											It is the current quantity, which goes back to {formatQuantity(
												snapshots[1]?.quantity ?? '0'
											)}.
										{/if}
									</p>
									{#if deleteError}
										<Notice tone="error">{deleteError}</Notice>
									{/if}
									<div class="ui-form__actions">
										<Button disabled={busy && !deleting} onclick={() => remove(snapshot)}
											>Delete entry</Button
										>
										<Button disabled={busy} onclick={() => keep(snapshot)}>Keep entry</Button>
									</div>
								</div>
							</td>
						</tr>
					{/if}
				{/each}
			</tbody>
		</Table>
		{#if snapshots.length >= LIMIT}
			<p class="ui-table-footer">Showing the newest {LIMIT} entries. There may be older ones.</p>
		{/if}
	{/if}
</section>
