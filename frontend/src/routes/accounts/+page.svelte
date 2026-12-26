<script lang="ts">
	import { page } from '$app/state';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { formatList, formatMoney } from '$lib/format';
	import { reload } from '$lib/moves';
	import { accountAddress, changesAddress } from '$lib/navigation';
	import { Figure, LinkButton, LoadProblem, PageHeader } from '$lib/ui';
	import AssetsTable from './AssetsTable.svelte';
	import AccountsTables from './AccountsTables.svelte';
	import { assetName, isZero } from './data';
	import MainAsset from './MainAsset.svelte';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	const isByAsset = $derived(page.url.searchParams.get('by') === 'asset');
	const accounts = $derived(data.state === 'ready' ? data.list.accounts : []);
	const active = $derived(accounts.filter((account) => account.closed === null));

	/** Each asset that net worth leaves out, with the accounts that hold it. */
	const gaps = $derived.by(() => {
		if (data.state !== 'ready') {
			return [];
		}
		const { assets } = data.book;
		return data.list.total.missing.map((asset) => ({
			asset,
			name: assetName(asset, assets),
			holders: active.filter(({ holdings }) =>
				holdings.some((holding) => holding.asset === asset && !isZero(holding.quantity))
			)
		}));
	});
</script>

<PageHeader title="Accounts">
	{#snippet actions()}
		<LinkButton href="/banks">Banks</LinkButton>
		{#if accounts.length > 0}
			<LinkButton href="/accounts/new" variant="primary">Add account</LinkButton>
		{/if}
	{/snippet}
</PageHeader>

<BooksProblem problem={data.problem} />

{#if data.state === 'failed'}
	{#if data.reason !== data.problem}
		<LoadProblem reason={data.reason} onretry={reload} />
	{/if}
{:else}
	{@const { main, assets } = data.book}
	{@const { total } = data.list}
	{#if accounts.length === 0}
		<div class="ui-section">
			<p>No accounts yet</p>
			<div><LinkButton href="/accounts/new" variant="primary">Add account</LinkButton></div>
		</div>
	{/if}
	{#if main === null}
		<MainAsset {assets} />
	{:else if accounts.length > 0}
		<Figure
			label="Net worth"
			value={total.value === null ? 'No price' : formatMoney(total.value, main)}
			tone={total.value === null ? 'warning' : 'neutral'}
		>
			{#each gaps as { asset, name, holders } (asset)}
				<p>
					Leaves out {name} in {formatList(holders.map((account) => account.name))}, because it has
					no price.
					{#if holders[0]}
						<a href="{accountAddress(holders[0].id)}?holding={encodeURIComponent(asset)}"
							>Add a price</a
						>
					{/if}
				</p>
			{/each}
			<p><a href={changesAddress({})}>What changed</a></p>
		</Figure>
	{/if}

	{#if accounts.length > 0}
		<nav class="ui-views" aria-label="View">
			<a href="/accounts" aria-current={isByAsset ? undefined : 'page'}>By account</a>
			<a href="/accounts?by=asset" aria-current={isByAsset ? 'page' : undefined}>By asset</a>
		</nav>
		{#if isByAsset}
			<AssetsTable list={data.list} book={data.book} />
		{:else}
			<AccountsTables list={data.list} book={data.book} />
		{/if}
	{/if}
{/if}
