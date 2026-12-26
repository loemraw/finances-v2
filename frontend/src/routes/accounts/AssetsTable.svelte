<script lang="ts">
	import type { Book } from '$lib/books/book';
	import { formatMoney, formatPrice, formatQuantity } from '$lib/format';
	import { accountAddress } from '$lib/navigation';
	import { Table } from '$lib/ui';
	import { assetName, type Accounts } from './data';

	let { list, book }: { list: Accounts; book: Book } = $props();

	const main = $derived(book.main);
	const accounts = $derived(new Map(list.accounts.map((account) => [account.id, account])));
</script>

{#if list.assets.length === 0}
	<p>Nothing in your accounts yet.</p>
{:else}
	<Table label="Assets" class="ui-table--assets">
		<thead>
			<tr>
				<th scope="col" data-fold="main">Asset</th>
				<th scope="col" class="ui-table__number" data-fold={main === null ? 'figure' : 'hide'}>
					Quantity
				</th>
				{#if main !== null}
					<th scope="col" class="ui-table__number" data-fold="hide">Price</th>
					<th scope="col" class="ui-table__number" data-fold="figure">Value</th>
				{/if}
			</tr>
		</thead>
		{#each list.assets as { asset, quantity, price, value, accounts: shares } (asset)}
			{@const name = assetName(asset, book.assets)}
			<tbody>
				<tr class="ui-table__group">
					<th scope="rowgroup" data-fold="main">
						{name}
						{#if name !== asset}<span class="ui-table__aside">{asset}</span>{/if}
					</th>
					<td
						class="ui-table__number ui-table__quantity"
						data-fold={main === null ? 'figure' : 'detail'}
					>
						{formatQuantity(quantity)}
					</td>
					{#if main !== null}
						{#if price !== null}
							<td class="ui-table__number ui-table__price" data-fold="detail">
								{formatPrice(price, main)}
							</td>
							<td class="ui-table__number" data-fold="figure">
								{value === null ? '—' : formatMoney(value, main)}
							</td>
						{:else if value !== null}
							<td class="ui-table__number" data-fold="hide"></td>
							<td class="ui-table__number" data-fold="figure">{formatMoney(value, main)}</td>
						{:else}
							<td class="ui-table__number" data-fold="figure">
								<span class="ui-table__warning">No price</span>
							</td>
							<td class="ui-table__number" data-fold="hide">—</td>
						{/if}
					{/if}
				</tr>
				{#each shares as share (share.id)}
					{@const account = accounts.get(share.id)}
					<tr>
						<th scope="row" data-fold="main">
							<a
								href={accountAddress(share.id)}
								data-short={(account?.name.length ?? 0) <= 10 ? 'true' : undefined}
								>{account?.name ?? share.id}</a
							>
							{#if account?.bank}<span class="ui-table__aside">{account.bank}</span>{/if}
						</th>
						<td class="ui-table__number" data-fold={main === null ? 'figure' : 'detail'}>
							{formatQuantity(share.quantity)}
						</td>
						{#if main !== null}
							<td class="ui-table__number" data-fold="hide"></td>
							<td class="ui-table__number" data-fold={share.value === null ? 'hide' : 'figure'}>
								{share.value === null ? '—' : formatMoney(share.value, main)}
							</td>
						{/if}
					</tr>
				{/each}
			</tbody>
		{/each}
	</Table>
{/if}
