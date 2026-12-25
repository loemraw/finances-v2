<script lang="ts">
	import { onDestroy, tick, untrack } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import { formatDate, formatList, formatMoney, formatPrice, formatQuantity } from '$lib/format';
	import { Button, Figure, LinkButton, Notice, PageHeader, Table } from '$lib/ui';
	import AddHoldingForm from './AddHoldingForm.svelte';
	import {
		hasNoPrice,
		isZero,
		namesOf,
		shortName,
		type AssetRate,
		type Holding,
		type HoldingValuation,
		type Snapshot
	} from './data';
	import History from './History.svelte';
	import { HoldingDraft } from './holding-draft.svelte';
	import {
		loadAccountPage,
		loadHistory,
		type AccountData,
		type AccountPage,
		type HoldingHistory
	} from './pages';
	import UpdateForm from './UpdateForm.svelte';

	interface Props {
		/** What the page shows first. It refreshes itself after a save. */
		initial: AccountData;
		/** The holding to start updating, which a link to add its price asks for. */
		askedId: number | null;
		/** A refresh found that there is no account to show any more. */
		onreplaced: (next: AccountPage) => void;
	}

	interface Status {
		at: 'holdings' | 'history';
		/** What was saved, or null if the open form says it. */
		text: (() => string) | null;
		/** What to say instead while the page is stale. */
		stale: string;
	}

	let { initial, askedId, onreplaced }: Props = $props();

	let loaded = $state.raw<AccountData>(untrack(() => initial));
	let actionError = $state<string | null>(null);
	let status = $state.raw<Status | null>(null);
	/**
	 * The load after a save failed, so the page may still show the figures from before it. Nothing
	 * new can start from those until a load works.
	 */
	let isStale = $state(false);
	let openForm = $state.raw<
		{ kind: 'update'; holdingId: number; startOnPrice: boolean } | { kind: 'add' } | null
	>(null);
	let draft = $state.raw<HoldingDraft | null>(null);
	/** The holding chosen in the history, whose entries may still be on their way. */
	let chosenId = $state(untrack(() => initial.history?.holdingId ?? null));
	let showEmpty = $state(false);
	let body: HTMLElement | undefined = $state();
	/** While something is being saved, nothing else on the page can start. */
	let busy = $state(false);
	let latestRefresh = 0;
	let latestChoice = 0;
	let isGone = false;

	const account = $derived(loaded.account);
	const valuation = $derived(loaded.valuation);
	const noPrice = $derived(valuation ? hasNoPrice(valuation, [{ account, valuation }]) : false);
	const isArchived = $derived(account.status === 'archived');
	const empty = $derived(account.holdings.filter((h) => isZero(h.quantity)));
	const hidesEmpty = $derived(empty.length > 0 && empty.length < account.holdings.length);
	const shown = $derived(
		account.holdings.filter((h) => !hidesEmpty || showEmpty || !isZero(h.quantity))
	);
	const updating = $derived.by(() => {
		const form = openForm;
		return form?.kind === 'update'
			? account.holdings.find((h) => h.id === form.holdingId)
			: undefined;
	});

	const money = (amount: string) => formatMoney(amount, loaded.currency.symbol);
	const count = (n: number) => `${n} empty ${n === 1 ? 'holding' : 'holdings'}`;
	const valuationOf = (holding: Holding): HoldingValuation | undefined =>
		valuation?.holdings.find((v) => v.holding_id === holding.id);

	/** Get the page's data again after a save, keeping what is shown until it arrives. */
	async function refresh(historyId = chosenId) {
		const thisRefresh = ++latestRefresh;
		const thisChoice = ++latestChoice;
		const next = await loadAccountPage(account.id, historyId);
		if (isGone || thisRefresh !== latestRefresh) {
			return;
		}
		if (next.state === 'failed') {
			isStale = true;
			if (thisChoice === latestChoice) {
				loaded = { ...loaded, history: keepEntries(chosenId) };
			}
		} else if (next.state !== 'ready') {
			onreplaced(next);
		} else if (thisChoice !== latestChoice) {
			// Another holding has been chosen since, and its entries come separately.
			isStale = false;
			loaded = { ...next, history: loaded.history };
		} else {
			chosenId = next.history?.holdingId ?? null;
			isStale = next.history?.problem != null;
			loaded = isStale ? { ...next, history: keepEntries(chosenId) } : next;
		}
	}

	/** The entries already shown, if they are this holding's. Another's must not stand under its name. */
	function keepEntries(holdingId: number | null): HoldingHistory | null {
		return loaded.history?.holdingId === holdingId || holdingId === null
			? loaded.history
			: { holdingId, snapshots: null, problem: null };
	}

	/** Show another holding's history, keeping the entries that are shown until it arrives. */
	async function choose(holdingId: number): Promise<void> {
		if (holdingId === chosenId && loaded.history?.snapshots) {
			return;
		}
		chosenId = holdingId;
		const thisChoice = ++latestChoice;
		const history = await loadHistory(account.id, holdingId);
		if (!isGone && thisChoice === latestChoice) {
			loaded = { ...loaded, history };
		}
	}

	async function focusOn(...selectors: string[]) {
		await tick();
		selectors
			.map((selector) => body?.querySelector<HTMLElement>(selector))
			.find((element) => element && !element.matches(':disabled'))
			?.focus();
	}

	/** Forget the last result, unless the page still shows figures from before it. */
	function clearStatus() {
		if (!isStale) {
			status = null;
		}
	}

	/** Refresh the page after a save, and say what was saved. */
	async function report(result: Status, historyId?: number) {
		await refresh(historyId);
		status = result;
	}

	async function refreshAgain() {
		await refresh();
		if (!isStale) {
			// The button that was pressed is gone.
			await focusOn('[data-result]', 'form :is(input, select)', 'h1');
		}
	}

	function openUpdate(holding: Holding) {
		if (updating?.id === holding.id) {
			void focusOn('form input');
			return;
		}
		clearStatus();
		void choose(holding.id);
		openForm = { kind: 'update', holdingId: holding.id, startOnPrice: false };
	}

	function openAdd() {
		if (openForm?.kind === 'add') {
			void focusOn('form select');
			return;
		}
		const held = new Set(account.holdings.map((h) => h.asset.id));
		const assets = loaded.assets.filter((asset) => !held.has(asset.id));
		draft = new HoldingDraft(loaded.currency, assets, loaded.prices);
		clearStatus();
		openForm = { kind: 'add' };
	}

	/** Open the form that the page starts with: the one its address asks for, or the first holding's. */
	function openFirst() {
		const asked = account.holdings.find((h) => h.id === askedId);
		if (isArchived) {
			return;
		}
		if (asked) {
			const hasPrice = valuationOf(asked)?.rate != null;
			openForm = { kind: 'update', holdingId: asked.id, startOnPrice: !hasPrice };
		} else if (account.holdings.length === 0) {
			openAdd();
		}
	}

	/** Close the open form and return to the button that opened it. */
	async function closeForm() {
		const opener = openForm;
		openForm = null;
		busy = false;
		if (opener?.kind === 'update') {
			// Emptying a holding can hide its button.
			await focusOn(
				`[data-update="${opener.holdingId}"]`,
				'[data-result]',
				'[data-toggle-empty]',
				'h1'
			);
		} else {
			await focusOn('[data-add-holding]', '[data-result]', 'h1');
		}
	}

	async function finishUpdate(
		holding: Holding,
		saved: { snapshot: Snapshot | null; rate: AssetRate | null }
	) {
		const savedFor = `Saved for ${formatDate(saved.snapshot?.as_of ?? saved.rate?.as_of ?? new Date().toISOString())}`;
		const stays = (
			what: string,
			asOf: string | null | undefined,
			savedAsOf: string | undefined
		): string[] =>
			asOf && savedAsOf && Date.parse(asOf) > Date.parse(savedAsOf)
				? [`The newer ${what} from ${formatDate(asOf)} stays current.`]
				: [];
		const result: Status = {
			at: 'holdings',
			text: () => {
				const current = account.holdings.find((h) => h.id === holding.id) ?? holding;
				return [
					`${savedFor}.`,
					...stays('quantity', current.as_of, saved.snapshot?.as_of),
					...stays('price', valuationOf(current)?.rate_as_of, saved.rate?.as_of)
				].join(' ');
			},
			stale: `${savedFor}, but the page couldn't refresh.`
		};
		await report(result, holding.id);
		await closeForm();
	}

	async function finishAdd(holding: Holding) {
		const name = shortName(holding.asset);
		const result: Status = {
			at: 'holdings',
			text: () => `Added ${name}.`,
			stale: `Saved. ${name} was added, but the page couldn't refresh.`
		};
		await report(result, holding.id);
		draft = null;
		await closeForm();
	}

	/** Part of what the open form saves was stored. The form says which part. */
	function finishPart(): Promise<void> {
		return report({
			at: 'holdings',
			text: null,
			stale: "Part of this was saved, but the page couldn't refresh."
		});
	}

	async function finishDelete(snapshot: Snapshot) {
		// An open form would still show the figure from before.
		openForm = null;
		const { history } = loaded;
		if (history?.snapshots) {
			const snapshots = history.snapshots.filter((s) => s.id !== snapshot.id);
			loaded = { ...loaded, history: { ...history, snapshots } };
		}
		const date = formatDate(snapshot.as_of);
		await report({
			at: 'history',
			text: () => `Deleted the entry for ${date}.`,
			stale: `Saved. The entry for ${date} was deleted, but the page couldn't refresh.`
		});
	}

	async function unarchive() {
		if (busy) {
			return;
		}
		busy = true;
		actionError = null;
		try {
			const active = await unwrap(
				api.PATCH('/api/accounts/{account_id}', {
					params: { path: { account_id: account.id } },
					body: { status: 'active', reason: 'Unarchive account' }
				})
			);
			if (isGone) {
				return;
			}
			await report({
				at: 'holdings',
				text: () => 'This account is no longer archived.',
				stale: "Saved. This account is no longer archived, but the page couldn't refresh."
			});
			if (isStale) {
				loaded = { ...loaded, account: active };
			}
			busy = false;
			await focusOn('[data-add-holding]', '[data-result]', 'h1');
		} catch (err) {
			actionError = reasonFor(err);
			busy = false;
		}
	}

	onDestroy(() => {
		isGone = true;
	});

	untrack(openFirst);
</script>

{#snippet result(at: Status['at'])}
	{#if status?.at === at && (isStale || status.text)}
		<div class={at === 'holdings' ? 'ui-section' : undefined} tabindex="-1" data-result>
			<Notice tone="status">
				{#if isStale}
					<div class="ui-stack ui-stack--sm">
						<p>{status.stale} The figures shown may be from before.</p>
						<div><Button disabled={busy} onclick={refreshAgain}>Try again</Button></div>
					</div>
				{:else}
					{status.text?.()}
				{/if}
			</Notice>
		</div>
	{/if}
{/snippet}

<div bind:this={body}>
	<PageHeader
		title={account.name}
		lead={[account.institution_name, account.mask].filter(Boolean).join(' ')}
	>
		{#snippet actions()}
			{#if !isArchived}
				<Button
					data-add-holding
					disabled={busy || isStale}
					aria-expanded={openForm?.kind === 'add' ? 'true' : undefined}
					onclick={openAdd}
				>
					Add holding
				</Button>
				<LinkButton href="/accounts/{account.id}/edit" disabled={busy}>Edit account</LinkButton>
			{/if}
		{/snippet}
	</PageHeader>

	{#if account.notes}
		<p class="ui-prose">{account.notes}</p>
	{/if}

	{#if isArchived}
		<div class="ui-section">
			<Notice>
				<div class="ui-stack ui-stack--sm">
					<p>This account is archived, so it doesn't count in net worth.</p>
					<div><Button onclick={unarchive}>Unarchive</Button></div>
				</div>
			</Notice>
			{#if actionError}
				<Notice tone="error">{actionError}</Notice>
			{/if}
		</div>
	{/if}

	{#if valuation && account.holdings.length > 0}
		<Figure
			label="Value"
			value={noPrice ? 'No price' : money(valuation.valued_total)}
			tone={noPrice ? 'warning' : 'neutral'}
		>
			{#if !valuation.is_valuation_complete}
				{@const unpriced = namesOf(valuation.missing_rate_asset_ids, [account])}
				{@const unknown = namesOf(valuation.unknown_asset_ids, [account])}
				{#if unpriced.length > 0}
					<p>
						Leaves out {formatList(unpriced)}, because {unpriced.length === 1
							? 'it has'
							: 'they have'} no price.
					</p>
				{/if}
				{#if unknown.length > 0}
					<p>Leaves out {formatList(unknown)}, because its currency isn't known.</p>
				{/if}
			{/if}
		</Figure>
	{/if}

	{@render result('holdings')}

	{#if account.holdings.length === 0}
		<p>Nothing in this account yet.</p>
	{:else}
		<Table label="Holdings" class="ui-table--holdings">
			<thead>
				<tr>
					<th scope="col" data-fold="main">Holding</th>
					<th scope="col" class="ui-table__number" data-fold="hide">Quantity</th>
					<th scope="col" class="ui-table__number" data-fold="hide">Price</th>
					<th scope="col" class="ui-table__number" data-fold="figure">Value</th>
					<td data-fold="hide"></td>
				</tr>
			</thead>
			<tbody>
				{#each shown as holding (holding.id)}
					{@const valued = valuationOf(holding)}
					{@const isCurrency = holding.asset.id === loaded.currency.id}
					{@const name = shortName(holding.asset)}
					<tr>
						<th scope="row" data-fold="main">
							{holding.asset.name}
							{#if holding.asset.symbol}
								<span class="ui-table__aside">{holding.asset.symbol}</span>
							{/if}
						</th>
						<td
							class="ui-table__number ui-table__quantity"
							data-fold="detail"
							data-unit={holding.asset.symbol}
						>
							{formatQuantity(holding.quantity)}
						</td>
						{#if isCurrency || (valued?.rate == null && isZero(holding.quantity))}
							<td class="ui-table__number" data-fold="hide"></td>
						{:else if valued?.rate != null}
							<td class="ui-table__number ui-table__price" data-fold="detail">
								{formatPrice(valued.rate, loaded.currency.symbol)}
							</td>
						{:else}
							<td class="ui-table__number" data-fold={valued?.value == null ? 'figure' : 'detail'}>
								<span class="ui-table__warning">No price</span>
							</td>
						{/if}
						{#if valued?.value != null}
							<td class="ui-table__number" data-fold="figure">{money(valued.value)}</td>
						{:else}
							<td class="ui-table__number" data-fold="hide">—</td>
						{/if}
						<td class="ui-table__action" data-fold="action">
							{#if !isArchived}
								<Button
									aria-label="Update {name}"
									aria-expanded={updating?.id === holding.id ? 'true' : undefined}
									data-update={holding.id}
									disabled={busy || isStale}
									onclick={() => openUpdate(holding)}
								>
									Update
								</Button>
							{/if}
						</td>
					</tr>
				{/each}
			</tbody>
		</Table>
	{/if}

	{#if updating && openForm?.kind === 'update'}
		{#key updating.id}
			<UpdateForm
				holding={updating}
				price={valuationOf(updating)}
				currency={loaded.currency}
				startOnPrice={openForm.startOnPrice}
				bind:busy
				onpartlysaved={finishPart}
				onsaved={(saved) => updating && finishUpdate(updating, saved)}
				oncancel={closeForm}
			/>
		{/key}
	{:else if openForm?.kind === 'add' && draft}
		<AddHoldingForm
			accountId={account.id}
			{draft}
			bind:busy
			onpartlysaved={finishPart}
			onsaved={finishAdd}
			oncancel={closeForm}
		/>
	{/if}

	{#if hidesEmpty}
		<div class="ui-table-footer">
			<Button
				variant="text"
				data-toggle-empty
				disabled={busy}
				onclick={() => (showEmpty = !showEmpty)}
			>
				{showEmpty ? 'Hide empty holdings' : `Show ${count(empty.length)}`}
			</Button>
		</div>
	{/if}

	{#if chosenId !== null && loaded.history}
		<History
			{account}
			holdingId={chosenId}
			history={loaded.history}
			bind:busy
			{isStale}
			onchoose={(id) => {
				clearStatus();
				return choose(id);
			}}
			onconfirm={clearStatus}
			ondeleted={finishDelete}
		>
			{#snippet notice()}{@render result('history')}{/snippet}
		</History>
	{/if}
</div>
