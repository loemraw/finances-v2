<script lang="ts">
	import { tick, untrack } from 'svelte';
	import { page } from '$app/state';
	import { api, ApiError, reasonFor, unwrap } from '$lib/api/client';
	import { formatDate, formatList, formatMoney, formatPrice, formatQuantity } from '$lib/format';
	import type { Side } from '$lib/input';
	import { Button, Figure, LinkButton, Notice, PageHeader, Table } from '$lib/ui';
	import AccountNotFound from '../AccountNotFound.svelte';
	import AddHoldingForm from '../AddHoldingForm.svelte';
	import CurrencySetup from '../CurrencySetup.svelte';
	import {
		hasNoPrice,
		isZero,
		leftOut,
		loadAssets,
		loadPrices,
		loadSnapshots,
		loadValuation,
		parseId,
		shortName,
		type Account,
		type AccountValuation,
		type Asset,
		type AssetRate,
		type Holding,
		type HoldingValuation,
		type Snapshot
	} from '../data';
	import History from '../History.svelte';
	import { HoldingDraft } from '../holding-draft.svelte';
	import LoadProblem from '../LoadProblem.svelte';
	import UpdateForm from '../UpdateForm.svelte';

	/** The most entries the backend lists, to look back past a run of zeros. */
	const MOST_SNAPSHOTS = 500;

	interface Loaded {
		account: Account;
		valuation: AccountValuation | undefined;
		currency: Asset;
		assets: Asset[];
		prices: Map<number, string>;
		/** The empty holdings that last held a debt, such as a paid-off credit card. */
		pastDebts: Set<number>;
	}

	let loaded = $state.raw<Loaded | null>(null);
	let needsCurrency = $state(false);
	let notFound = $state(false);
	let loadError = $state<string | null>(null);
	let actionError = $state<string | null>(null);
	let status = $state<{ at: 'holdings' | 'history'; text: string } | null>(null);
	let openForm = $state.raw<
		{ kind: 'update'; holdingId: number; startOnPrice: boolean } | { kind: 'add' } | null
	>(null);
	let draft = $state.raw<HoldingDraft | null>(null);
	let historyHoldingId = $state<number | null>(null);
	let showEmpty = $state(false);
	let body: HTMLElement | undefined = $state();
	/** While something is being saved, nothing else on the page can start. */
	let busy = $state(false);
	let latestLoad = 0;

	const account = $derived(loaded?.account ?? null);
	const isArchived = $derived(account?.status === 'archived');
	const empty = $derived(account?.holdings.filter((h) => isZero(h.quantity)) ?? []);
	const hidesEmpty = $derived(empty.length > 0 && empty.length < (account?.holdings.length ?? 0));
	const shown = $derived(
		account?.holdings.filter((h) => !hidesEmpty || showEmpty || !isZero(h.quantity)) ?? []
	);
	const updating = $derived.by(() => {
		const form = openForm;
		return form?.kind === 'update'
			? account?.holdings.find((h) => h.id === form.holdingId)
			: undefined;
	});

	const money = (amount: string) => formatMoney(amount, loaded?.currency.symbol ?? null);
	const count = (n: number) => `${n} empty ${n === 1 ? 'holding' : 'holdings'}`;
	const valuationOf = (holding: Holding, from = loaded): HoldingValuation | undefined =>
		from?.valuation?.holdings.find((v) => v.holding_id === holding.id);

	function sideOf(holding: Holding): Side {
		return holding.quantity.startsWith('-') || loaded?.pastDebts.has(holding.id) ? 'owe' : 'own';
	}

	async function fetchAll(id: number): Promise<Loaded | null> {
		const { assets, currency } = await loadAssets();
		if (currency === null) {
			return null;
		}
		const account = await unwrap(
			api.GET('/api/accounts/{account_id}', { params: { path: { account_id: id } } })
		);
		const [valuation, prices, histories] = await Promise.all([
			loadValuation(),
			loadPrices(),
			Promise.all(
				account.holdings
					.filter((holding) => isZero(holding.quantity))
					.map((holding) => loadSnapshots(id, holding.id, MOST_SNAPSHOTS))
			)
		]);
		return {
			account,
			valuation: valuation.accounts.find((v) => v.account_id === id),
			currency,
			assets,
			prices,
			pastDebts: new Set(
				histories.flatMap((history) => {
					const last = history.find((snapshot) => !isZero(snapshot.quantity));
					return last?.quantity.startsWith('-') ? [last.holding_id] : [];
				})
			)
		};
	}

	/** Load the page's data, keeping what is shown until the new data arrives. */
	async function load() {
		const thisLoad = ++latestLoad;
		const id = parseId(page.params.id);
		loadError = null;
		try {
			// An address that can't be an account still asks for the main currency first.
			const next = id === null ? (await loadAssets()).currency : await fetchAll(id);
			if (thisLoad !== latestLoad) {
				return;
			}
			needsCurrency = next === null;
			notFound = next !== null && id === null;
			loaded = next !== null && 'account' in next ? next : null;
			const holdings = loaded?.account.holdings ?? [];
			if (!holdings.some((holding) => holding.id === historyHoldingId)) {
				historyHoldingId = lastUpdated(holdings)?.id ?? null;
			}
		} catch (err) {
			if (thisLoad !== latestLoad) {
				return;
			}
			if (err instanceof ApiError && err.status === 404) {
				notFound = true;
			} else {
				loadError = reasonFor(err);
			}
		}
	}

	/** The holding with the newest quantity, and one that isn't empty if several are as new. */
	function lastUpdated(holdings: Holding[]): Holding | undefined {
		const emptyLast = [...holdings].sort(
			(a, b) => Number(isZero(a.quantity)) - Number(isZero(b.quantity))
		);
		return emptyLast.reduce<Holding | undefined>(
			(latest, holding) =>
				!latest || (holding.as_of ?? '') > (latest.as_of ?? '') ? holding : latest,
			undefined
		);
	}

	/** Load an account from scratch, and open the form its address asks for. */
	async function start() {
		loaded = null;
		needsCurrency = notFound = showEmpty = busy = false;
		openForm = draft = status = actionError = historyHoldingId = null;
		await load();
		const asked = parseId(page.url.searchParams.get('holding') ?? undefined);
		const holding = account?.holdings.find((h) => h.id === asked);
		if (holding && !isArchived) {
			const hasPrice = valuationOf(holding)?.rate != null;
			openForm = { kind: 'update', holdingId: holding.id, startOnPrice: !hasPrice };
		}
	}

	async function focusOn(...selectors: string[]) {
		await tick();
		selectors
			.map((selector) => body?.querySelector<HTMLElement>(selector))
			.find((element) => element)
			?.focus();
	}

	function toggleUpdate(holding: Holding) {
		if (updating?.id === holding.id) {
			void closeForm();
			return;
		}
		status = null;
		openForm = { kind: 'update', holdingId: holding.id, startOnPrice: false };
	}

	function toggleAdd() {
		if (openForm?.kind === 'add') {
			void closeForm();
		} else if (loaded) {
			const held = new Set(loaded.account.holdings.map((h) => h.asset.id));
			const assets = loaded.assets.filter((asset) => !held.has(asset.id));
			draft = new HoldingDraft(loaded.currency, assets, loaded.prices);
			status = null;
			openForm = { kind: 'add' };
		}
	}

	/** Close the open form and return to the button that opened it. */
	async function closeForm() {
		const opener = openForm;
		openForm = null;
		busy = false;
		if (opener?.kind === 'update') {
			// Emptying a holding can hide its button.
			await focusOn(`[data-update="${opener.holdingId}"]`, '[data-toggle-empty]');
		} else {
			await focusOn('[data-add-holding]');
		}
	}

	async function finishUpdate(
		holding: Holding,
		saved: { snapshot: Snapshot | null; rate: AssetRate | null }
	) {
		historyHoldingId = holding.id;
		await load();
		const current = account?.holdings.find((h) => h.id === holding.id) ?? holding;
		const sentences = [
			`Saved for ${formatDate(saved.snapshot?.as_of ?? saved.rate?.as_of ?? new Date().toISOString())}.`
		];
		const stays = (
			what: string,
			asOf: string | null | undefined,
			savedAsOf: string | undefined
		) => {
			if (asOf && savedAsOf && Date.parse(asOf) > Date.parse(savedAsOf)) {
				sentences.push(`The newer ${what} from ${formatDate(asOf)} stays current.`);
			}
		};
		stays('quantity', current.as_of, saved.snapshot?.as_of);
		stays('price', valuationOf(current)?.rate_as_of, saved.rate?.as_of);
		status = { at: 'holdings', text: sentences.join(' ') };
		await closeForm();
	}

	async function finishAdd(holding: Holding) {
		historyHoldingId = holding.id;
		await load();
		status = { at: 'holdings', text: `Added ${shortName(holding.asset)}.` };
		draft = null;
		await closeForm();
	}

	async function finishDelete(snapshot: Snapshot) {
		// An open form would still show the figure from before.
		openForm = null;
		await load();
		status = { at: 'history', text: `Deleted the entry for ${formatDate(snapshot.as_of)}.` };
	}

	async function unarchive() {
		if (busy || account === null) {
			return;
		}
		const id = account.id;
		busy = true;
		actionError = null;
		try {
			await unwrap(
				api.PATCH('/api/accounts/{account_id}', {
					params: { path: { account_id: id } },
					body: { status: 'active', reason: 'Unarchive account' }
				})
			);
			if (account?.id !== id) {
				return;
			}
			await load();
			busy = false;
			status = { at: 'holdings', text: 'This account is no longer archived.' };
			await focusOn('[data-add-holding]');
		} catch (err) {
			if (account?.id === id) {
				actionError = reasonFor(err);
				busy = false;
			}
		}
	}

	$effect(() => {
		void page.params.id;
		void page.url.search;
		untrack(() => void start());
	});
</script>

{#if notFound}
	<AccountNotFound />
{:else if needsCurrency && !loadError}
	<CurrencySetup onsaved={start} />
{:else if !loaded || !account}
	{#if loadError}
		<LoadProblem reason={loadError} onretry={start} />
	{:else}
		<p class="ui-loading">Loading…</p>
	{/if}
{:else}
	{@const valuation = loaded.valuation}
	{@const noPrice = valuation ? hasNoPrice(valuation, [{ account, valuation }]) : false}
	<div bind:this={body}>
		<PageHeader
			title={account.name}
			lead={[account.institution_name, account.mask].filter(Boolean).join(' ')}
			back={{ label: 'All accounts', href: '/accounts' }}
		>
			{#snippet actions()}
				{#if !isArchived}
					<Button
						data-add-holding
						disabled={busy}
						aria-expanded={openForm?.kind === 'add' ? 'true' : undefined}
						onclick={toggleAdd}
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

		{#if loadError}
			<div class="ui-section">
				<LoadProblem reason={loadError} disabled={busy} onretry={load} />
			</div>
		{/if}

		{#if valuation}
			<Figure
				label="Value"
				value={noPrice ? 'No price' : money(valuation.valued_total)}
				tone={noPrice ? 'warning' : 'neutral'}
			>
				{#if !valuation.is_valuation_complete}
					{@const names = leftOut(valuation, [account])}
					<p>
						Leaves out {formatList(names)}, because {names.length === 1 ? 'it has' : 'they have'} no price.
					</p>
				{/if}
			</Figure>
		{/if}

		{#if status?.at === 'holdings'}
			<div class="ui-section">
				<Notice tone="status">{status.text}</Notice>
			</div>
		{/if}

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
							<td class="ui-table__number" data-fold="detail">
								{formatQuantity(holding.quantity)}
							</td>
							{#if isCurrency}
								<td class="ui-table__number" data-fold="hide"></td>
							{:else if valued?.rate != null}
								<td class="ui-table__number ui-table__price" data-fold="detail">
									{formatPrice(valued.rate, loaded.currency.symbol)}
								</td>
							{:else}
								<td
									class="ui-table__number"
									data-fold={valued?.value == null ? 'figure' : 'detail'}
								>
									<span class="ui-table__warning">No price</span>
								</td>
							{/if}
							{#if valued?.value != null}
								<td class="ui-table__number" data-fold="figure">{money(valued.value)}</td>
							{:else}
								<td class="ui-table__number" data-fold="hide"></td>
							{/if}
							<td class="ui-table__action" data-fold="action">
								{#if !isArchived}
									<Button
										aria-label="Update {name}"
										aria-expanded={updating?.id === holding.id ? 'true' : undefined}
										data-update={holding.id}
										disabled={busy}
										onclick={() => toggleUpdate(holding)}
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
					initialSide={sideOf(updating)}
					startOnPrice={openForm.startOnPrice}
					bind:busy
					onpartlysaved={load}
					onsaved={(saved) => updating && finishUpdate(updating, saved)}
					oncancel={closeForm}
				/>
			{/key}
		{:else if openForm?.kind === 'add' && draft}
			<AddHoldingForm
				accountId={account.id}
				{draft}
				bind:busy
				onpartlysaved={load}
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

		{#if historyHoldingId !== null}
			<History
				{account}
				bind:holdingId={historyHoldingId}
				bind:busy
				status={status?.at === 'history' ? status.text : null}
				onclearstatus={() => (status = null)}
				ondeleted={finishDelete}
			/>
		{/if}
	</div>
{/if}
