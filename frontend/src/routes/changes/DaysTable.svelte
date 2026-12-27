<script lang="ts">
	import type { Asset } from '$lib/books/book';
	import { addDays } from '$lib/days';
	import { formatGain, formatRecentDate, isVisible } from '$lib/format';
	import { changesAddress } from '$lib/navigation';
	import { Table } from '$lib/ui';
	import { assetName, type Account } from '../accounts/data';
	import { reasonName, type Day } from './data';

	interface Props {
		days: Day[];
		since: string;
		until: string;
		of: string | null;
		main: string;
		assets: Asset[];
		accounts: Account[];
	}

	let { days, since, until, of, main, assets, accounts }: Props = $props();

	const isShown = (day: string) => day === until && addDays(since, 1) === until;

	function nameOf({ kind, name }: NonNullable<Day['largest']>): string {
		if (kind === 'price' || kind === 'no_price') {
			return `${assetName(name, assets)}${kind === 'price' ? ' price' : ', no price'}`;
		}
		return reasonName({ kind, account: name }, accounts);
	}
</script>

<Table label="Day by day" class="ui-table--days">
	<thead>
		<tr>
			<th scope="col" data-fold="main">Day</th>
			<th scope="col" class="ui-table__number" data-fold="figure">Change</th>
			<th scope="col" class="ui-table__number" data-fold="hide">Money</th>
			<th scope="col" class="ui-table__number" data-fold="hide">Prices</th>
			<th scope="col" data-fold="hide">Mostly</th>
		</tr>
	</thead>
	<tbody>
		{#each days as day (day.date)}
			<tr>
				<th scope="row" data-fold="main">
					<a
						href={changesAddress({ since: addDays(day.date, -1), until: day.date, of })}
						aria-current={isShown(day.date) ? 'true' : undefined}
						data-short="true">{formatRecentDate(day.date)}</a
					>
				</th>
				<td class="ui-table__number" data-fold="figure">{formatGain(day.change, main)}</td>
				<td class="ui-table__number" data-fold="hide">{formatGain(day.money, main)}</td>
				<td class="ui-table__number" data-fold="hide">{formatGain(day.prices, main)}</td>
				<td data-fold="detail">
					{#if day.largest}
						{nameOf(day.largest)}
						<span class="ui-amount">{formatGain(day.largest.effect, main)}</span>
					{/if}
					{#if day.not_explained !== null && isVisible(day.not_explained, main)}
						<span class="ui-table__note">
							<span class="ui-amount">{formatGain(day.not_explained, main)}</span> not explained
						</span>
					{/if}
				</td>
			</tr>
		{/each}
	</tbody>
</Table>
