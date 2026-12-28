<script lang="ts">
	import type { Asset } from '$lib/books/book';
	import { formatGain, formatPrice, formatQuantity } from '$lib/format';
	import { Button, Table } from '$lib/ui';
	import { assetName } from '../accounts/data';
	import { formatPercent, signOf, type PriceReason } from './data';

	interface Props {
		reasons: PriceReason[];
		total: string;
		main: string;
		assets: Asset[];
		compact: boolean;
	}

	let { reasons, total, main, assets, compact = $bindable() }: Props = $props();

	const id = $props.id();
	const price = (amount: string | null) => (amount === null ? '—' : formatPrice(amount, main));

	function describe({ asset, from_price: from, to_price: to, is_first }: PriceReason): string {
		if (asset === main) {
			return 'Exchange rates in your transactions';
		}
		if (is_first && to !== null) {
			return 'Got its first price';
		}
		if (from === null || to === null) {
			return 'It has no price, so only the money paid or received for it counts';
		}
		return from === to ? 'Bought or sold for something else' : '';
	}
</script>

<section class="ui-budget ui-changes-section" aria-labelledby="{id}-prices">
	<div class="ui-total">
		<div class="ui-prices__heading">
			<h3 id="{id}-prices" class="ui-section__title">Prices</h3>
			<div class="ui-prices__layouts" role="group" aria-label="Prices layout">
				<Button aria-pressed={!compact} onclick={() => (compact = false)}>Columns</Button>
				<Button aria-pressed={compact} onclick={() => (compact = true)}>Compact</Button>
			</div>
		</div>
		<strong class="ui-total__figure" data-sign={signOf(total)}>{formatGain(total, main)}</strong>
	</div>
	{#if reasons.length > 0}
		<Table label="Prices" class="ui-table--prices">
			<thead>
				<tr>
					<th scope="col">Asset</th>
					<th scope="col" class="ui-table__number">Held</th>
					{#if !compact}<th scope="col" class="ui-table__number">Start price</th>{/if}
					<th scope="col" class="ui-table__number">End price</th>
					<th scope="col" class="ui-table__number">Price change</th>
					<th scope="col" class="ui-table__number">Effect</th>
				</tr>
			</thead>
			<tbody>
				{#each reasons as reason (reason.asset)}
					{@const { asset, quantity, effect, from_price: from, to_price: to } = reason}
					{@const percent = asset === main ? null : (reason.price_change_percent ?? null)}
					{@const name = assetName(asset, assets)}
					{@const note = describe(reason)}
					<tr>
						<th scope="row" data-fold="main">
							{name}
							{#if name !== asset}<span class="ui-prices__ticker">{asset}</span>{/if}
							{#if note}<span class="ui-prices__note">{note}</span>{/if}
						</th>
						<td class="ui-table__number" data-label="Held">
							{asset === main ? '—' : formatQuantity(quantity, asset)}
						</td>
						{#if !compact}
							<td class="ui-table__number" data-label="Start price">{price(from)}</td>
						{/if}
						<td class="ui-table__number" data-label="End price">
							{price(to)}
							{#if compact && from !== null}<span class="ui-prices__note">from {price(from)}</span
								>{/if}
						</td>
						<td class="ui-table__number" data-label="Price change" data-sign={signOf(percent)}>
							{formatPercent(percent)}
						</td>
						<td
							class="ui-table__number ui-prices__effect"
							data-fold="figure"
							data-sign={signOf(effect)}
						>
							{formatGain(effect, main)}
						</td>
					</tr>
				{/each}
			</tbody>
		</Table>
	{:else}
		<p>Prices changed nothing.</p>
	{/if}
</section>
