<script lang="ts">
	import type { Asset } from '$lib/books/book';
	import { formatGain, formatPrice, formatQuantity } from '$lib/format';
	import { Table } from '$lib/ui';
	import { assetName, isZero } from '../accounts/data';
	import type { PriceReason } from './data';

	interface Props {
		reasons: PriceReason[];
		main: string;
		assets: Asset[];
	}

	let { reasons, main, assets }: Props = $props();

	const price = (amount: string) => formatPrice(amount, main);

	function describe({ asset, from_price: from, to_price: to, is_first }: PriceReason): string {
		if (asset === main) {
			return 'Exchange rates in your transactions';
		}
		if (is_first && to !== null) {
			return `Got its first price, ${price(to)}`;
		}
		if (from === null || to === null) {
			return 'It has no price, so only the money paid or received for it counts';
		}
		return from === to
			? `${price(to)}, bought or sold for something else`
			: `${price(from)} → ${price(to)}`;
	}
</script>

<Table label="Prices" class="ui-table--reasons">
	<thead>
		<tr>
			<th scope="col" data-fold="main">Asset</th>
			<th scope="col" data-fold="hide">Price of one</th>
			<th scope="col" class="ui-table__number" data-fold="figure">Change</th>
		</tr>
	</thead>
	<tbody>
		{#each reasons as reason (reason.asset)}
			{@const { asset, quantity, effect } = reason}
			{@const name = assetName(asset, assets)}
			<tr>
				<th scope="row" data-fold="main">
					{name}
					{#if name !== asset}<span class="ui-table__aside">{asset}</span>{/if}
				</th>
				<td data-fold="detail">
					{describe(reason)}{#if asset !== main}, <span class="ui-amount"
							>{isZero(quantity) ? 'none' : formatQuantity(quantity, asset)} held</span
						>{/if}
				</td>
				<td class="ui-table__number" data-fold="figure">{formatGain(effect, main)}</td>
			</tr>
		{/each}
	</tbody>
</Table>
