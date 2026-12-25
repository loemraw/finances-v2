<script lang="ts">
	import { onMount } from 'svelte';
	import { reasonFor } from '$lib/api/client';
	import { formatList, formatMoney, formatRecentDate } from '$lib/format';
	import { Button, Figure, LinkButton, PageHeader, Table } from '$lib/ui';
	import CurrencySetup from './CurrencySetup.svelte';
	import {
		hasNoPrice,
		isZero,
		leftOut,
		loadAccounts,
		loadAssets,
		loadValuation,
		type Account,
		type AccountValuation,
		type Asset,
		type Total,
		type Valuation
	} from './data';
	import LoadProblem from './LoadProblem.svelte';

	interface Row {
		account: Account;
		valuation: AccountValuation | undefined;
	}

	let currency = $state.raw<Asset | null>(null);
	let accounts = $state.raw<Account[]>([]);
	let valuation = $state.raw<Valuation | null>(null);
	let needsCurrency = $state(false);
	let loadError = $state<string | null>(null);
	let showArchived = $state(false);

	const rows = $derived<Row[]>(
		accounts.map((account) => ({
			account,
			valuation: valuation?.accounts.find((v) => v.account_id === account.id)
		}))
	);
	const active = $derived(rows.filter(({ account }) => account.status === 'active'));
	const archived = $derived(rows.filter(({ account }) => account.status === 'archived'));
	const banks = $derived(
		(valuation?.institutions ?? []).map((total) => ({
			total,
			rows: active.filter(({ account }) => account.institution_name === total.institution_name)
		}))
	);

	/** Each asset that net worth leaves out, with the holdings of it. */
	const gaps = $derived.by(() => {
		const ids = [
			...(valuation?.missing_rate_asset_ids ?? []),
			...(valuation?.unknown_asset_ids ?? [])
		];
		return ids.flatMap((id) => {
			const holdings = active.flatMap(({ account }) =>
				account.holdings
					.filter((holding) => holding.asset.id === id && !isZero(holding.quantity))
					.map((holding) => ({ account, holding }))
			);
			const first = holdings[0];
			return first ? [{ asset: first.holding.asset, holdings, first }] : [];
		});
	});

	const money = (amount: string) => formatMoney(amount, currency?.symbol ?? null);
	const count = (n: number) => `${n} archived ${n === 1 ? 'account' : 'accounts'}`;

	async function load() {
		loadError = null;
		try {
			const loaded = await loadAssets();
			needsCurrency = loaded.currency === null;
			if (loaded.currency === null) {
				return;
			}
			[accounts, valuation] = await Promise.all([loadAccounts(), loadValuation()]);
			currency = loaded.currency;
		} catch (err) {
			loadError = reasonFor(err);
		}
	}

	onMount(() => {
		void load();
	});
</script>

{#snippet head()}
	<thead>
		<tr>
			<th scope="col" data-fold="main">Account</th>
			<th scope="col" data-fold="hide">Updated</th>
			<th scope="col" data-fold="figure">Value</th>
		</tr>
	</thead>
{/snippet}

{#snippet value(total: Total, parts: Row[])}
	{#if hasNoPrice(total, parts)}
		<span class="ui-table__warning">No price</span>
	{:else}
		{money(total.valued_total)}
		{#if !total.is_valuation_complete}
			<span class="ui-table__note">
				Leaves out {formatList(
					leftOut(
						total,
						parts.map(({ account }) => account)
					)
				)}
			</span>
		{/if}
	{/if}
{/snippet}

{#snippet accountRow({ account, valuation }: Row, bank: string | null)}
	<tr>
		<th scope="row" data-fold="main">
			<a href="/accounts/{account.id}" data-short={account.name.length <= 10 ? 'true' : undefined}
				>{account.name}</a
			>
			{#if bank}<span class="ui-table__aside">{bank}</span>{/if}
			{#if account.mask}<span class="ui-table__aside">{account.mask}</span>{/if}
		</th>
		<td
			class="ui-table__updated"
			data-fold="detail"
			data-never={valuation?.as_of ? undefined : 'true'}
		>
			{valuation?.as_of ? formatRecentDate(valuation.as_of) : 'Never'}
		</td>
		<td data-fold="figure">
			{#if valuation}{@render value(valuation, [{ account, valuation }])}{/if}
		</td>
	</tr>
{/snippet}

{#if needsCurrency && !loadError}
	<CurrencySetup onsaved={load} />
{:else}
	<PageHeader title="Accounts">
		{#snippet actions()}
			{#if valuation && accounts.length > 0}
				<LinkButton href="/accounts/new" variant="primary">Add account</LinkButton>
			{/if}
		{/snippet}
	</PageHeader>

	{#if loadError}
		<LoadProblem reason={loadError} onretry={load} />
	{:else if !valuation}
		<p class="ui-loading">Loading…</p>
	{:else if accounts.length === 0}
		<div class="ui-stack">
			<p>No accounts yet</p>
			<div><LinkButton href="/accounts/new" variant="primary">Add account</LinkButton></div>
		</div>
	{:else}
		{@const noPrice = hasNoPrice(valuation, active)}
		<Figure
			label="Net worth"
			value={noPrice ? 'No price' : money(valuation.valued_total)}
			tone={noPrice ? 'warning' : 'neutral'}
		>
			{#each gaps as { asset, holdings, first } (asset.id)}
				<p>
					Leaves out {asset.name} in {formatList(holdings.map(({ account }) => account.name))},
					{#if asset.is_unknown}
						because its currency isn't known.
					{:else}
						because it has no price.
						<a href="/accounts/{first.account.id}?holding={first.holding.id}">Add a price</a>
					{/if}
				</p>
			{/each}
		</Figure>

		{#if active.length > 0}
			<Table label="Accounts" class="ui-table--accounts">
				{@render head()}
				{#each banks as { total, rows } (total.institution_name)}
					<tbody>
						<tr class="ui-table__group">
							<th scope="rowgroup" data-fold="main">{total.institution_name ?? 'No bank'}</th>
							<td data-fold="hide"></td>
							<td data-fold="figure">
								{@render value(total, rows)}
							</td>
						</tr>
						{#each rows as row (row.account.id)}
							{@render accountRow(row, null)}
						{/each}
					</tbody>
				{/each}
			</Table>
		{:else}
			<p>All your accounts are archived.</p>
		{/if}

		{#if archived.length > 0}
			<div class="ui-table-footer">
				<Button variant="text" onclick={() => (showArchived = !showArchived)}>
					{showArchived ? `Hide archived accounts` : `Show ${count(archived.length)}`}
				</Button>
			</div>
			{#if showArchived}
				<section class="ui-section">
					<h2 class="ui-section__title">Archived</h2>
					<Table label="Archived" class="ui-table--accounts">
						{@render head()}
						<tbody>
							{#each archived as row (row.account.id)}
								{@render accountRow(row, row.account.institution_name)}
							{/each}
						</tbody>
					</Table>
				</section>
			{/if}
		{/if}
	{/if}
{/if}
