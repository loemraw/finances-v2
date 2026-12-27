<script lang="ts">
	import type { Book } from '$lib/books/book';
	import {
		formatChange,
		formatList,
		formatMoney,
		formatQuantity,
		formatRecentDate
	} from '$lib/format';
	import { accountAddress } from '$lib/navigation';
	import { Button, Table } from '$lib/ui';
	import { assetName, isZero, type Account, type Accounts, type Total } from './data';

	let { list, book }: { list: Accounts; book: Book } = $props();

	const main = $derived(book.main);
	let showArchived = $state(false);

	const active = $derived(list.accounts.filter((account) => account.closed === null));
	const archived = $derived(
		list.accounts
			.filter((account) => account.closed !== null)
			.sort((a, b) => a.name.localeCompare(b.name))
	);

	const count = (n: number) => `${n} archived ${n === 1 ? 'account' : 'accounts'}`;
</script>

{#snippet head()}
	<thead>
		<tr>
			<th scope="col" data-fold="main">Account</th>
			<th scope="col" data-fold="hide">Updated</th>
			<th scope="col" data-fold="figure">{main === null ? 'Holds' : 'Value'}</th>
		</tr>
	</thead>
{/snippet}

{#snippet value(total: Total)}
	{#if total.value === null}
		<span class="ui-table__warning">No price</span>
	{:else}
		{formatMoney(total.value, main)}
		{#if total.missing.length > 0}
			<span class="ui-table__note"
				>Leaves out {formatList(total.missing.map((asset) => assetName(asset, book.assets)))}</span
			>
		{/if}
	{/if}
{/snippet}

{#snippet quantities(account: Account)}
	{#each account.holdings as { asset, quantity } (asset)}
		{#if !isZero(quantity) || account.holdings.length === 1}
			<div class="ui-table__holding">{formatQuantity(quantity, asset)} {asset}</div>
		{/if}
	{/each}
{/snippet}

{#snippet accountRow(account: Account, bank: string | null)}
	<tr>
		<th scope="row" data-fold="main">
			<a
				href={accountAddress(account.id)}
				data-short={account.name.length <= 10 ? 'true' : undefined}>{account.name}</a
			>
			{#if bank}<span class="ui-table__aside">{bank}</span>{/if}
			{#if account.last4}<span class="ui-table__aside">{account.last4}</span>{/if}
		</th>
		<td
			class="ui-table__updated"
			data-fold="detail"
			data-never={account.updated ? undefined : 'true'}
		>
			{account.updated ? formatRecentDate(account.updated) : 'Never'}
		</td>
		<td data-fold="figure">
			{#if account.holdings.length === 0}
				<span class="ui-table__empty">Empty</span>
			{:else if main === null}
				{@render quantities(account)}
			{:else}
				{@render value(account.total)}
			{/if}
			{#if account.bank_says?.differs && account.closed === null}
				{@const { quantity, asset } = account.bank_says.balance}
				<span class="ui-table__note ui-table__note--line">
					The bank has {formatChange(quantity, asset)}
				</span>
			{/if}
		</td>
	</tr>
{/snippet}

{#if active.length > 0}
	<Table label="Accounts" class="ui-table--accounts">
		{@render head()}
		{#each list.banks as { bank, total } (bank)}
			<tbody>
				<tr class="ui-table__group">
					<th scope="rowgroup" data-fold="main">{bank ?? 'No bank'}</th>
					<td data-fold="hide"></td>
					<td data-fold="figure">
						{#if main !== null}{@render value(total)}{/if}
					</td>
				</tr>
				{#each active.filter((account) => account.bank === bank) as account (account.id)}
					{@render accountRow(account, null)}
				{/each}
			</tbody>
		{/each}
	</Table>
{:else}
	<p>All your accounts are archived.</p>
{/if}

{#if archived.length > 0}
	<div class="ui-table-footer">
		<Button onclick={() => (showArchived = !showArchived)}>
			{showArchived ? `Hide archived accounts` : `Show ${count(archived.length)}`}
		</Button>
	</div>
	{#if showArchived}
		<section class="ui-section">
			<h2 class="ui-section__title">Archived</h2>
			<Table label="Archived" class="ui-table--accounts">
				{@render head()}
				<tbody>
					{#each archived as account (account.id)}
						{@render accountRow(account, account.bank)}
					{/each}
				</tbody>
			</Table>
		</section>
	{/if}
{/if}
